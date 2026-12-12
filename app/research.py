"""Research harness: hundreds of strategy variants, evaluated so that we do not fool ourselves.

Why this exists: if you test 300 variants on one data set and keep the best one, the best one
looks good by pure chance. The protocol below is built to make that visible instead of hiding it:

  1. ONE pass of the engine per (symbol, timeframe) records every candidate setup with all of its
     context (POI flags, V-shape/displacement, order flow, bias, session hour, both target variants).
     Every variant is then just a cheap filter + exit simulation on those recorded setups.
  2. Time is split per symbol: train (first 50%), validation (next 25%), holdout (last 25%).
     Variants are ranked on TRAIN only, survivors must also be positive on VALIDATION.
  3. The holdout is shown only with --final, and only for survivors. Change the grid after looking at
     it and the holdout is burnt - the number you got is then just another in-sample number.
  4. Next to every candidate we print the "noise ceiling": the best avgR that N pure-noise variants
     would be expected to reach with that many trades. A train result below it proves nothing.
  5. A random-entry baseline (random time, random direction, same stop size, same costs) shows what
     "no edge" looks like after costs.

Usage:
    python -m app.research --symbols BTCUSDT,XAUUSDT,XAGUSDT --tfs 15m,30m,1h \\
        --start 2024-12-01 --end 2026-11-30 --variants 300 --top 10
    ... add --final once, after you are happy with the protocol (not with the results).
"""
import argparse
import dataclasses
import datetime as dt
import math
import os
import random
import statistics
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from typing import Optional

from .backtest import ladder_exit, load1m, resample
from .config import TF_SECONDS, Config
from .detector import Engine
from .models import Candle, Signal

NY = "America/New_York"
SESSIONS = ["", "2-11", "2-5,8-11", "8-12", "7-17", "3-6,9-12"]  # hours in New York time
WARMUP_DAYS = 5

_C1M: dict[str, list[Candle]] = {}  # filled before the workers are forked


def _init_worker(history: dict[str, list[Candle]]) -> None:
    global _C1M
    _C1M = history


# ------------------------------------------------------------------ recording pass
def record_cfg(tf: str) -> Config:
    return Config(
        timeframe=tf, max_candles=1500, strategies="ifvg,cisd", record=True,
        session_tz=NY, asia_sess="20-24", htf_tf="1h", htf_pivot_k=3, htf_pools=True, use_ob=True,
        target_mode="pools", of_min=0, require_sweep=False, cisd_min_liq=0, cisd_require_disp=False,
        cisd_of_min=0, min_rr=0.0, min_risk_pct=0.0, zone_max_age=100, pivot_k=3, min_fvg_atr=0.3,
        max_trades_day=0, htf_bias="off", sessions="")


def record(symbol: str, tf: str) -> tuple[str, str, list[tuple[int, Signal]]]:
    candles = resample(_C1M[symbol], TF_SECONDS[tf])
    eng = Engine(record_cfg(tf))
    out = []
    for k, c in enumerate(candles):
        for s in eng.add_closed(Candle(c.t, c.o, c.h, c.l, c.c, c.v, c.delta)):
            out.append((k, s))
    return symbol, tf, out


# ------------------------------------------------------------------ variants
@dataclasses.dataclass(frozen=True)
class Variant:
    tf: str
    kinds: str  # cisd | ifvg | both
    poi: bool  # cisd: at least one liquidity / zone flag
    disp: bool  # cisd: V-shape + displacement
    sweep: bool  # ifvg: sweep before the inversion
    of_min: int  # order-flow flags required (delta / cvd_div / absorption)
    sess: str  # New York hours, "" = all day
    no_weekend: bool
    per_day: int  # max entries per local day, 0 = unlimited
    bias: str  # off | struct | ema | dol
    target: str  # ltf | pools
    min_rr: float
    min_risk: float  # % of price
    exit: str  # single | ladder
    tp2: float
    tp3: float
    be: bool
    hold: int  # candles

    def label(self) -> str:
        ex = "1xTP" if self.exit == "single" else f"TP1/{self.tp2}R/{self.tp3}R{'+BE' if self.be else ''}"
        return (f"{self.tf} {self.kinds} poi={int(self.poi)} disp={int(self.disp)} sw={int(self.sweep)} "
                f"of>={self.of_min} sess={self.sess or 'all'} wk={int(self.no_weekend)} day<={self.per_day} "
                f"bias={self.bias} tgt={self.target} rr>={self.min_rr} risk>={self.min_risk}% {ex} hold={self.hold}")


def sample_variants(n: int, tfs: list[str], seed: int) -> list[Variant]:
    rng = random.Random(seed)
    seen: set[Variant] = set()
    out: list[Variant] = []
    tries = 0
    while len(out) < n and tries < n * 50:
        tries += 1
        ex = rng.choice(["single", "ladder"])
        v = Variant(
            tf=rng.choice(tfs), kinds=rng.choice(["cisd", "ifvg", "both"]), poi=rng.random() < 0.6,
            disp=rng.random() < 0.6, sweep=rng.random() < 0.5, of_min=rng.choice([0, 0, 1, 2]),
            sess=rng.choice(SESSIONS), no_weekend=rng.random() < 0.5, per_day=rng.choice([0, 1, 1, 2]),
            bias=rng.choice(["off", "off", "struct", "ema", "dol"]), target=rng.choice(["ltf", "pools"]),
            min_rr=rng.choice([1.0, 1.5, 2.0]), min_risk=rng.choice([0.0, 0.2, 0.4]), exit=ex,
            tp2=rng.choice([2.0, 2.5, 3.0]) if ex == "ladder" else 0.0,
            tp3=rng.choice([4.0, 5.0]) if ex == "ladder" else 0.0,
            be=rng.random() < 0.5 if ex == "ladder" else False, hold=rng.choice([48, 144, 288]))
        if v not in seen:
            seen.add(v)
            out.append(v)
    return out


def in_hours(spec: str, h: int) -> bool:
    return Engine._in_hours(spec, h)


def passes(v: Variant, s: Signal) -> bool:
    f = s.flags
    if v.kinds != "both" and s.kind != v.kinds:
        return False
    if s.kind == "cisd":
        if v.poi and f.get("n_liq", 0) < 1:
            return False
        if v.disp and not (f.get("v_shape") and f.get("disp")):
            return False
    elif v.sweep and not f.get("sweep"):
        return False
    if sum(bool(f.get(x)) for x in ("delta", "cvd_div", "absorption")) < v.of_min:
        return False
    if v.sess and not in_hours(v.sess, f["hour"]):
        return False
    if v.no_weekend and f["wd"] >= 5:
        return False
    if v.bias != "off" and f["b_" + v.bias] != s.direction:
        return False
    t = f["t_pools"] if v.target == "pools" else f["t_ltf"]
    if t is None:
        return False
    risk = abs(s.entry - s.stop)
    if risk <= 0 or risk / s.entry * 100 < v.min_risk:
        return False
    return abs(t - s.entry) / risk >= v.min_rr


# ------------------------------------------------------------------ exits
def single_exit(candles: list[Candle], k: int, s: Signal, max_hold: int) -> tuple[float, str, int]:
    long = s.direction == "long"
    risk = abs(s.entry - s.stop)
    end = min(k + max_hold, len(candles) - 1)
    for j in range(k + 1, end + 1):
        c = candles[j]
        if (c.l <= s.stop) if long else (c.h >= s.stop):  # SL wins ties
            return -1.0, "sl", j
        if (c.h >= s.target) if long else (c.l <= s.target):
            return abs(s.target - s.entry) / risk, "tp", j
    move = (candles[end].c - s.entry) if long else (s.entry - candles[end].c)
    return move / risk, "timeout", end


def ladder_targets(s: Signal, target: float, v: Variant) -> tuple[float, float]:
    risk = abs(s.entry - s.stop)
    if s.direction == "long":
        tp2 = max(s.entry + v.tp2 * risk, target)
        return tp2, max(s.entry + v.tp3 * risk, tp2)
    tp2 = min(s.entry - v.tp2 * risk, target)
    return tp2, min(s.entry - v.tp3 * risk, tp2)


def run_variant(v: Variant, sigs: list[tuple[int, Signal]], candles: list[Candle], fee_bps: float,
                slip_bps: float) -> list[tuple[int, float, float]]:
    """-> [(signal time, net R, gross R)], one position at a time, per-day budget by local day."""
    out = []
    busy = -1
    day_n: dict[int, int] = defaultdict(int)
    lcfg = Config(tp_q1=40, tp_q2=30, move_be=v.be)
    for k, s in sigs:
        if k <= busy or not passes(v, s):
            continue
        day = s.flags["dkey"]
        if v.per_day and day_n[day] >= v.per_day:
            continue
        target = s.flags["t_pools"] if v.target == "pools" else s.flags["t_ltf"]
        sig = dataclasses.replace(s, target=target)
        if v.exit == "ladder":
            sig.tp2, sig.tp3 = ladder_targets(s, target, v)
            r, _why, end = ladder_exit(candles, k, sig, v.hold, lcfg)
        else:
            r, _why, end = single_exit(candles, k, sig, v.hold)
        risk = abs(s.entry - s.stop)
        cost = 2 * (fee_bps + slip_bps) / 1e4 * s.entry / risk
        out.append((s.t, r - cost, r))
        day_n[day] += 1
        busy = end
    return out


def random_baseline(candles: list[Candle], sigs: list[tuple[int, Signal]], fee_bps: float, slip_bps: float,
                    seed: int = 1, m: int = 400) -> Optional[float]:
    """avgR after costs of random entries with the stop size of the real setups: what 'no edge' looks like."""
    if len(candles) < 700 or not sigs:
        return None
    rng = random.Random(seed)
    risks = sorted(abs(s.entry - s.stop) / s.entry for _, s in sigs)
    med = risks[len(risks) // 2]
    rs = []
    for _ in range(m):
        k = rng.randrange(300, len(candles) - 300)
        d = rng.choice(("long", "short"))
        e = candles[k].c
        risk = e * med
        stop, tgt = (e - risk, e + 1.5 * risk) if d == "long" else (e + risk, e - 1.5 * risk)
        s = Signal(0, -1, d, candles[k].t, e, stop, tgt, 1.5, 0.0, 0.0)
        r, _w, _e = single_exit(candles, k, s, 144)
        rs.append(r - 2 * (fee_bps + slip_bps) / 1e4 * e / risk)
    return sum(rs) / len(rs)


# ------------------------------------------------------------------ statistics
def summarize(rs: list[float]) -> dict:
    n = len(rs)
    if n == 0:
        return {"n": 0, "avg": 0.0, "pf": 0.0, "win": 0.0, "sd": 0.0}
    wins = sum(r for r in rs if r > 0)
    loss = -sum(r for r in rs if r <= 0)
    return {"n": n, "avg": sum(rs) / n, "pf": (wins / loss) if loss > 0 else float("inf"),
            "win": 100 * sum(1 for r in rs if r > 0) / n, "sd": statistics.pstdev(rs) if n > 1 else 0.0}


def noise_ceiling(sd: float, n: int, n_variants: int) -> float:
    """Expected best avgR among n_variants pure-noise variants with n trades each (normal approximation)."""
    if n < 2 or n_variants < 2:
        return 0.0
    return sd / math.sqrt(n) * math.sqrt(2 * math.log(n_variants))


def split_bounds(candles: list[Candle]) -> tuple[int, int, int]:
    t0, t1 = candles[0].t, candles[-1].t
    return t0 + WARMUP_DAYS * 86400, t0 + int(0.5 * (t1 - t0)), t0 + int(0.75 * (t1 - t0))


def split_of(t: int, b: tuple[int, int, int]) -> Optional[str]:
    if t < b[0]:
        return None
    return "train" if t < b[1] else "val" if t < b[2] else "hold"


def fmt_s(st: dict) -> str:
    if st["n"] == 0:
        return "n=0"
    pf = "inf" if st["pf"] == float("inf") else f"{st['pf']:.2f}"
    return f"n={st['n']:<4} avgR={st['avg']:+.3f} PF={pf:<5} win={st['win']:.0f}%"


# ------------------------------------------------------------------ main
def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbols", default="BTCUSDT")
    ap.add_argument("--market", default="futures", choices=["futures", "spot"])
    ap.add_argument("--tfs", default="15m,30m,1h")
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", required=True)
    ap.add_argument("--variants", type=int, default=300)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--min-train-n", type=int, default=60, help="pooled trades needed in train to be ranked")
    ap.add_argument("--fee-bps", type=float, default=5.0)
    ap.add_argument("--slip-bps", type=float, default=0.0)
    ap.add_argument("--workers", type=int, default=0, help="0 = number of CPUs")
    ap.add_argument("--final", action="store_true", help="also show the holdout, for the survivors only")
    ap.add_argument("--csv", help="write all variants (train/validation) to this file")
    ap.add_argument("--no-trials", action="store_true", help="do not append the variants to data/reports/trials.csv")
    args = ap.parse_args(argv)

    symbols = [x.strip() for x in args.symbols.split(",") if x.strip()]
    tfs = [x.strip() for x in args.tfs.split(",") if x.strip()]
    cache = os.path.join(os.environ.get("DATA_DIR", "./data"), "cache")
    start, end = dt.date.fromisoformat(args.start), dt.date.fromisoformat(args.end)
    for sym in symbols:
        print(f"Pobieram {sym} {args.market} 1m {start}..{end} ...", file=sys.stderr)
        _C1M[sym] = load1m(sym, args.market, start, end, cache)
        if len(_C1M[sym]) < 5000:
            print(f"  uwaga: {sym} ma tylko {len(_C1M[sym])} swiec 1m w tym okresie", file=sys.stderr)
    symbols = [s for s in symbols if len(_C1M[s]) >= 5000]
    if not symbols:
        sys.exit("Brak danych (sprawdz daty / symbol / dostep do data.binance.vision).")

    tasks = [(s, tf) for s in symbols for tf in tfs]
    print(f"Zapis setupow: {len(tasks)} zadan (symbol x timeframe) ...", file=sys.stderr)
    workers = args.workers or os.cpu_count() or 1
    sigs: dict[tuple[str, str], list[tuple[int, Signal]]] = {}
    with ProcessPoolExecutor(max_workers=min(workers, len(tasks)), initializer=_init_worker, initargs=(_C1M,)) as ex:
        for sym, tf, out in ex.map(record, [t[0] for t in tasks], [t[1] for t in tasks]):
            sigs[(sym, tf)] = out
            print(f"  {sym} {tf}: {len(out)} kandydatow", file=sys.stderr)
    candles = {key: resample(_C1M[key[0]], TF_SECONDS[key[1]]) for key in sigs}
    bounds = {key: split_bounds(c) for key, c in candles.items() if len(c) > 10}

    variants = sample_variants(args.variants, tfs, args.seed)
    n_var = len(variants)
    rows = []
    for v in variants:
        per = {"train": [], "val": [], "hold": []}
        per_sym_hold: dict[str, list[float]] = defaultdict(list)
        for sym in symbols:
            key = (sym, v.tf)
            if key not in bounds:
                continue
            for t, r, _g in run_variant(v, sigs[key], candles[key], args.fee_bps, args.slip_bps):
                sp = split_of(t, bounds[key])
                if sp:
                    per[sp].append(r)
                    if sp == "hold":
                        per_sym_hold[sym].append(r)
        rows.append((v, {k: summarize(x) for k, x in per.items()}, per_sym_hold))

    if not args.no_trials:
        # every sampled variant is one tried idea; train/val rows are logged, holdout only under --final
        from . import trials
        sym_key = ",".join(symbols)
        period = f"{start}..{end} cost={args.fee_bps}+{args.slip_bps}bps"
        batch = []
        for v, st, _ph in rows:
            for sp in ("train", "val"):
                x = st[sp]
                n = x["n"]
                sd = x["sd"] * math.sqrt(n / (n - 1)) if n > 1 else 0.0  # pstdev -> sample sd
                batch.append({"source": "research", "label": f"{v.label()} | {period}", "symbol": sym_key,
                              "split": sp, "n_trades": n, "avg_r": x["avg"], "sd_r": sd, "note": f"seed={args.seed}"})
        trials.log_batch(batch)

    print(f"\nOkres {start}..{end}, symbole: {', '.join(symbols)}, timeframe'y: {', '.join(tfs)}")
    print(f"Wariantow: {n_var}, koszt {args.fee_bps + args.slip_bps:.1f} bps na strone, "
          f"podzial: train 50% / walidacja 25% / holdout 25% (kazdy symbol osobno)\n")

    ranked = [r for r in rows if r[1]["train"]["n"] >= args.min_train_n]
    pos = sum(1 for r in ranked if r[1]["train"]["avg"] > 0)
    print(f"Z {n_var} wariantow {len(ranked)} ma >= {args.min_train_n} transakcji w train; "
          f"{pos} z nich jest dodatnich w train.")
    if ranked:
        med = statistics.median(r[1]["train"]["avg"] for r in ranked)
        print(f"Mediana avgR w train po kosztach: {med:+.3f}R (to jest koszt 'braku przewagi').")
    print("\nWejscia losowe (ten sam rozmiar stopa, te same koszty), srednie avgR - tak wyglada brak przewagi:")
    for (sym, tf), c in sorted(candles.items()):
        b = random_baseline(c, sigs[(sym, tf)], args.fee_bps, args.slip_bps)
        if b is not None:
            print(f"  {sym} {tf}: {b:+.3f}R")

    ranked.sort(key=lambda r: r[1]["train"]["avg"], reverse=True)
    top = ranked[:args.top]
    print(f"\nTOP {len(top)} po train (sprawdzone na walidacji; 'szum' = oczekiwane maksimum z czystego szumu "
          f"przy {n_var} wariantach):\n")
    survivors = []
    for i, (v, st, _ph) in enumerate(top, 1):
        tr, va = st["train"], st["val"]
        ceil = noise_ceiling(tr["sd"], tr["n"], n_var)
        ok_val = va["n"] >= 20 and va["avg"] > 0
        beats = tr["avg"] > ceil
        if ok_val:
            survivors.append((v, st, _ph))
        print(f"{i:>2}. {v.label()}")
        print(f"    train {fmt_s(tr)} | szum<= {ceil:+.3f} {'(ponad szumem)' if beats else '(w zasiegu szumu)'}")
        print(f"    walid {fmt_s(va)} -> {'PRZECHODZI' if ok_val else 'odpada'}")
    print(f"\nPrzezylo walidacje: {len(survivors)} z {len(top)}.")
    if len(survivors) <= len(top) / 2:
        print("Mniej niz polowa top wariantow przezyla walidacje: typowy obraz dobierania szumu.")

    if args.final:
        print("\n=== HOLDOUT (dane, ktorych nie uzywano do wyboru) - tylko dla ocalalych ===")
        if not survivors:
            print("Brak ocalalych wariantow.")
        good = 0
        for v, st, ph in survivors:
            h = st["hold"]
            good += h["n"] >= 15 and h["avg"] > 0
            if not args.no_trials:
                from . import trials
                hn = h["n"]
                trials.log_trial("research", f"{v.label()} | {start}..{end} cost={args.fee_bps}+{args.slip_bps}bps",
                                 ",".join(symbols), "hold", hn, h["avg"],
                                 h["sd"] * math.sqrt(hn / (hn - 1)) if hn > 1 else 0.0, note="final")
            print(f"- {v.label()}\n    holdout {fmt_s(h)}")
            for sym, rs in sorted(ph.items()):
                print(f"      {sym}: {fmt_s(summarize(rs))}")
        if survivors:
            print(f"\nDodatnich na holdout: {good} z {len(survivors)}.")
            print("Jesli to nadal wyglada dobrze: potwierdz na innych symbolach/okresach i dopiero papierowy handel.")
    else:
        print("\n(Holdout ukryty. Gdy protokol Cie zadowala, a nie wyniki, uruchom jeszcze raz z --final.)")

    if not args.no_trials:
        from . import trials
        sm = trials.summary()
        print(f"\nDziennik prob: {sm['trials']} unikalnych pomyslow w {trials.path()}; prog t >= {sm['bar']} "
              f"i >= {sm['min_trades']} transakcji (python -m app.trials).")

    if args.csv:
        import csv
        with open(args.csv, "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["variant", "train_n", "train_avgR", "train_pf", "val_n", "val_avgR", "val_pf"])
            for v, st, _ in rows:
                w.writerow([v.label(), st["train"]["n"], round(st["train"]["avg"], 4), round(st["train"]["pf"], 3),
                            st["val"]["n"], round(st["val"]["avg"], 4), round(st["val"]["pf"], 3)])
        print(f"Zapisano {args.csv}")


if __name__ == "__main__":
    main()
