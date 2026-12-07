"""Backtest of the IFVG engine on Binance 1m klines (they carry taker-buy volume, so delta is exact).

    python -m app.backtest --symbol BTCUSDT --tf 5m --start 2026-06-01 --end 2026-11-30 [--strategy cisd]

Data comes from data.binance.vision (daily USD-M futures klines, cached in DATA_DIR/cache) and is
resampled to --tf. The *same* Engine as the live app generates the signals.

Trade simulation (deliberately conservative):
  * entry = close of the retest candle, one position at a time (use --overlap to allow more);
  * if SL and TP are both inside one candle, SL is assumed to be hit first;
  * after --max-hold candles the trade is closed at the close;
  * costs: --fee-bps per side + --slip-bps per side, charged in R.
The last --oos fraction of the period is reported separately (out-of-sample).
"""
import argparse
import csv
import dataclasses
import datetime as dt
import io
import os
import sys
import zipfile
from collections import defaultdict

import httpx

from .config import Config, TF_SECONDS
from .detector import Engine
from .models import Candle, Signal

BASE = "https://data.binance.vision/data/{mk}/daily/klines/{sym}/1m/{sym}-1m-{day}.zip"


# ------------------------------------------------------------------ data
def parse_klines_csv(text: str) -> list[Candle]:
    out = []
    for row in csv.reader(io.StringIO(text)):
        if not row or not row[0].strip().isdigit():
            continue  # header
        ts = int(row[0])
        if ts > 10**14:  # microseconds (spot, 2025+)
            ts //= 1000
        vol, buy = float(row[5]), float(row[9])
        out.append(Candle(ts // 1000, float(row[1]), float(row[2]), float(row[3]), float(row[4]),
                          vol, delta=2 * buy - vol))
    return out


def fetch_day(sym: str, market: str, day: dt.date, cache: str) -> list[Candle]:
    os.makedirs(cache, exist_ok=True)
    path = os.path.join(cache, f"{market}-{sym}-1m-{day}.zip")
    if not os.path.exists(path):
        mk = "futures/um" if market == "futures" else "spot"
        r = httpx.get(BASE.format(mk=mk, sym=sym, day=day), timeout=60, follow_redirects=True)
        if r.status_code == 404:
            return []
        r.raise_for_status()
        with open(path, "wb") as fh:
            fh.write(r.content)
    with zipfile.ZipFile(path) as z:
        return parse_klines_csv(z.read(z.namelist()[0]).decode())


def resample(c1m: list[Candle], tf: int) -> list[Candle]:
    out: list[Candle] = []
    for c in c1m:
        b = c.t // tf * tf
        if out and out[-1].t == b:
            x = out[-1]
            x.h, x.l, x.c = max(x.h, c.h), min(x.l, c.l), c.c
            x.v += c.v
            x.delta += c.delta
        else:
            out.append(Candle(b, c.o, c.h, c.l, c.c, c.v, c.delta))
    return out


def load(sym, market, start: dt.date, end: dt.date, tf: int, cache: str) -> list[Candle]:
    c1m: list[Candle] = []
    d = start
    while d <= end:
        c1m += fetch_day(sym, market, d, cache)
        d += dt.timedelta(days=1)
    return resample(c1m, tf)


# ------------------------------------------------------------------ simulation
@dataclasses.dataclass
class Trade:
    t: int
    direction: str
    entry: float
    r: float  # result in R, after costs
    reason: str  # tp | sl | timeout
    flags: dict
    kind: str = "ifvg"
    gross: float = 0.0  # result in R before costs
    risk_pct: float = 0.0  # stop distance as % of price


def simulate(candles: list[Candle], cfg: Config, max_hold=100, fee_bps=5.0, slip_bps=1.0,
             overlap=False) -> list[Trade]:
    eng = Engine(cfg)
    idx_by_t = {}
    pending: list[tuple[int, Signal]] = []
    for k, c in enumerate(candles):
        idx_by_t[c.t] = k
        for s in eng.add_closed(Candle(c.t, c.o, c.h, c.l, c.c, c.v, c.delta)):
            pending.append((k, s))

    trades: list[Trade] = []
    busy_until = -1
    for k, s in pending:
        if not overlap and k <= busy_until:
            continue
        risk = abs(s.entry - s.stop)
        long = s.direction == "long"
        result, reason, end = None, "timeout", min(k + max_hold, len(candles) - 1)
        for j in range(k + 1, end + 1):
            c = candles[j]
            hit_sl = c.l <= s.stop if long else c.h >= s.stop
            hit_tp = c.h >= s.target if long else c.l <= s.target
            if hit_sl:  # SL wins ties
                result, reason, end = -1.0, "sl", j
                break
            if hit_tp:
                result, reason, end = abs(s.target - s.entry) / risk, "tp", j
                break
        if result is None:
            move = (candles[end].c - s.entry) if long else (s.entry - candles[end].c)
            result = move / risk
        cost = 2 * (fee_bps + slip_bps) / 1e4 * s.entry / risk
        trades.append(Trade(s.t, s.direction, s.entry, result - cost, reason, s.flags,
                            s.kind, result, risk / s.entry * 100))
        busy_until = end
    return trades


# ------------------------------------------------------------------ stats
def stats(trades: list[Trade]) -> dict:
    n = len(trades)
    if n == 0:
        return {"n": 0}
    rs = [t.r for t in trades]
    wins = [r for r in rs if r > 0]
    losses = [r for r in rs if r <= 0]
    eq, peak, dd = 0.0, 0.0, 0.0
    for r in rs:
        eq += r
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    return {
        "n": n, "win%": round(100 * len(wins) / n, 1), "avgR": round(sum(rs) / n, 3),
        "totalR": round(sum(rs), 2),
        "PF": round(sum(wins) / -sum(losses), 2) if losses and sum(losses) < 0 else float("inf"),
        "maxDD_R": round(dd, 2),
    }


def monthly(trades: list[Trade]) -> str:
    """Stability check: n / net R / gross avgR per calendar month (UTC)."""
    by: dict[str, list[Trade]] = defaultdict(list)
    for t in trades:
        by[dt.datetime.fromtimestamp(t.t, dt.timezone.utc).strftime("%Y-%m")].append(t)
    return " | ".join(f"{m}: n={len(ts)} net={sum(x.r for x in ts):+.1f}R brutto={sum(x.gross for x in ts) / len(ts):+.2f}"
                      for m, ts in sorted(by.items()))


def diag(trades: list[Trade]) -> str:
    """Where does the result come from: gross edge vs costs, stop size, exit reasons."""
    if not trades:
        return ""
    n = len(trades)
    gross = sum(t.gross for t in trades) / n
    net = sum(t.r for t in trades) / n
    risk = sum(t.risk_pct for t in trades) / n
    ex = {k: sum(1 for t in trades if t.reason == k) for k in ("tp", "sl", "timeout")}
    return (f"brutto avgR={gross:+.3f}  koszty={gross - net:.3f}R/trans.  sredni stop={risk:.2f}% ceny  "
            f"wyjscia: TP={ex['tp']} SL={ex['sl']} timeout={ex['timeout']}")


def fmt(name: str, st: dict) -> str:
    if st["n"] == 0:
        return f"{name:<28} brak transakcji"
    return (f"{name:<28} n={st['n']:<4} win={st['win%']:>5}%  avgR={st['avgR']:>6}  totalR={st['totalR']:>7}  "
            f"PF={st['PF']:<5}  maxDD={st['maxDD_R']}R")


def report(name: str, candles: list[Candle], cfg: Config, args) -> list[Trade]:
    trades = simulate(candles, cfg, args.max_hold, args.fee_bps, args.slip_bps, args.overlap)
    cut = candles[int(len(candles) * (1 - args.oos))].t
    ins = [t for t in trades if t.t < cut]
    oos = [t for t in trades if t.t >= cut]
    print(fmt(name + " [all]", stats(trades)))
    print(fmt(name + " [in-sample]", stats(ins)))
    print(fmt(name + " [OOS]", stats(oos)))
    print("    " + diag(trades))
    if getattr(args, "monthly", False) and trades:
        print("    miesiecznie: " + monthly(trades))
    kinds = sorted({t.kind for t in trades})
    if len(kinds) > 1:
        for k in kinds:
            print(fmt("  - tylko " + k, stats([t for t in trades if t.kind == k])))
    return trades


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbol", default="BTCUSDT")
    ap.add_argument("--market", default="futures", choices=["futures", "spot"])
    ap.add_argument("--tf", default="5m", choices=list(TF_SECONDS))
    ap.add_argument("--start", required=True, help="YYYY-MM-DD")
    ap.add_argument("--end", required=True, help="YYYY-MM-DD (inclusive)")
    ap.add_argument("--strategy", default="ifvg,cisd", help="ifvg, cisd or ifvg,cisd")
    ap.add_argument("--min-risk-pct", type=float, default=0.0,
                    help="skip setups whose stop is closer than this %% of price (cost filter)")
    ap.add_argument("--htf-tf", default="4h", choices=["1h", "4h", "1d"], help="timeframe of the bias")
    ap.add_argument("--htf-bias", default="off", choices=["off", "struct", "ema", "dol"])
    ap.add_argument("--sessions", default="", help='UTC hours, e.g. "7-11,13-17"')
    ap.add_argument("--max-trades-day", type=int, default=0)
    ap.add_argument("--target-mode", default="ltf", choices=["ltf", "htf"])
    ap.add_argument("--min-rr", type=float, default=1.5)
    ap.add_argument("--monthly", action="store_true", help="print n / R per month for every variant")
    ap.add_argument("--daytrade", action="store_true",
                    help="compare day-trade variants: HTF bias, sessions, 1 trade/day, HTF targets")
    ap.add_argument("--max-hold", type=int, default=100)
    ap.add_argument("--fee-bps", type=float, default=5.0)
    ap.add_argument("--slip-bps", type=float, default=1.0)
    ap.add_argument("--oos", type=float, default=0.3, help="fraction of the period reported as out-of-sample")
    ap.add_argument("--overlap", action="store_true")
    ap.add_argument("--no-compare", action="store_true", help="skip the filter-ablation variants")
    ap.add_argument("--csv", help="write trades of the main run to this CSV")
    args = ap.parse_args(argv)

    cache = os.path.join(os.environ.get("DATA_DIR", "./data"), "cache")
    tf = TF_SECONDS[args.tf]
    start, end = dt.date.fromisoformat(args.start), dt.date.fromisoformat(args.end)
    print(f"Pobieram {args.symbol} {args.market} 1m {start}..{end} (cache: {cache}) ...", file=sys.stderr)
    candles = load(args.symbol, args.market, start, end, tf, cache)
    if len(candles) < 200:
        sys.exit("Za malo danych (sprawdz daty i dostep do data.binance.vision).")
    print(f"{len(candles)} swiec {args.tf}, {len(candles) * tf / 86400:.0f} dni\n")

    base = Config(timeframe=args.tf, max_candles=1500, strategies=args.strategy,
                  min_risk_pct=args.min_risk_pct, htf_tf=args.htf_tf, htf_bias=args.htf_bias,
                  sessions=args.sessions, max_trades_day=args.max_trades_day,
                  target_mode=args.target_mode, min_rr=args.min_rr)
    main_trades = report("pelny setup", candles, base, args)
    if args.daytrade:
        print("\nTryb day-trade (kazdy wariant osobno; patrz brutto avgR i n):")
        nb = dataclasses.replace(base, htf_bias="off", sessions="", max_trades_day=0, target_mode="ltf")
        report("referencja (bez biasu)", candles, nb, args)
        for m in ("struct", "ema", "dol"):
            report(f"bias {m} ({args.htf_tf})", candles, dataclasses.replace(nb, htf_bias=m), args)
        sess = "7-11,13-17"
        report(f"sesje {sess} UTC", candles, dataclasses.replace(nb, sessions=sess), args)
        report("cele HTF (RR>=min)", candles, dataclasses.replace(nb, target_mode="htf"), args)
        for m in ("struct", "ema", "dol"):
            report(f"bias {m} + sesje + 1/dzien + cele HTF", candles,
                   dataclasses.replace(nb, htf_bias=m, sessions=sess, max_trades_day=1, target_mode="htf"), args)
    if not args.no_compare:
        print("\nAblacja filtrow (czy order flow, sweep i plynnosc cokolwiek dodaja?):")
        if "ifvg" in args.strategy:
            ib = dataclasses.replace(base, strategies="ifvg")
            report("IFVG bez order flow", candles, dataclasses.replace(ib, of_min=0), args)
            report("IFVG bez sweepa", candles, dataclasses.replace(ib, require_sweep=False), args)
        if "cisd" in args.strategy:
            cb = dataclasses.replace(base, strategies="cisd")
            report("CISD bez POI (MIN_LIQ=0)", candles, dataclasses.replace(cb, cisd_min_liq=0), args)
            report("CISD bez displacement/V", candles, dataclasses.replace(cb, cisd_require_disp=False), args)
            report("CISD bez POI i bez disp.", candles,
                   dataclasses.replace(cb, cisd_min_liq=0, cisd_require_disp=False), args)
            report("CISD + order flow (>=1 flaga)", candles, dataclasses.replace(cb, cisd_of_min=1), args)
            report("CISD + plynnosc >=2 flagi", candles, dataclasses.replace(cb, cisd_min_liq=2), args)

    by = defaultdict(list)
    for t in main_trades:
        by[t.direction].append(t)
    print()
    for d, ts in by.items():
        print(fmt("kierunek " + d, stats(ts)))
    if args.csv:
        with open(args.csv, "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["time_utc", "direction", "entry", "R", "reason", "flags"])
            for t in main_trades:
                w.writerow([dt.datetime.fromtimestamp(t.t, dt.timezone.utc).isoformat(), t.direction,
                            t.entry, round(t.r, 3), t.reason, t.flags])
        print(f"\nTransakcje zapisane do {args.csv}")
    print("\nUwaga: wynik historyczny nie jest gwarancja; sprawdz OOS i liczbe transakcji (n) przed wnioskami.")


if __name__ == "__main__":
    main()
