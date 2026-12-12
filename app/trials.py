"""Trial log: every idea that was ever tested goes into one CSV, the failures too.

Why: test enough worthless ideas and the best of them clears any fixed threshold by luck.
The only defence is to count the ideas and raise the bar with the count. Rule used here:

    bar(N) = max(3.0, expected maximum of N pure-noise t-statistics)

N = number of DISTINCT ideas logged so far (same label + symbol twice is one idea, a re-run is not a new try).
bar(10) ~ 3.0, bar(1000) ~ 3.2, bar(10000) ~ 3.8.  A result passes only with >= MIN_TRADES trades
and t >= bar(N).  t = mean R / sd(R) * sqrt(n) over trades; it is a screening number, not a proof.

    python -m app.trials            # summary of the log
    python -m app.trials --tail 20  # last rows
"""
import argparse
import csv
import datetime as dt
import math
import os
import statistics
import threading
from typing import Iterable, Optional

FIELDS = ["ts", "source", "label", "symbol", "split", "n_trades", "avg_r", "sd_r", "t_stat",
          "trial_no", "bar", "passes", "note"]
MIN_TRADES = 100
BASE_BAR = 3.0
_lock = threading.Lock()


def path() -> str:
    return os.path.join(os.environ.get("DATA_DIR", "./data"), "reports", "trials.csv")


def expected_max(n: int) -> float:
    """Expected maximum of n standard normal draws (Blom's approximation)."""
    if n < 2:
        return 0.0
    return statistics.NormalDist().inv_cdf((n - 0.375) / (n + 0.25))


def bar(n_trials: int) -> float:
    return max(BASE_BAR, expected_max(n_trials))


def t_stat(n: int, avg: float, sd: float) -> float:
    """t = mean / sd * sqrt(n); sd is the sample standard deviation of per-trade R."""
    if n < 2 or sd <= 0:
        return 0.0
    return avg / sd * math.sqrt(n)


def stats_of(rs: Iterable[float]) -> tuple[int, float, float]:
    rs = list(rs)
    n = len(rs)
    if n == 0:
        return 0, 0.0, 0.0
    return n, sum(rs) / n, (statistics.stdev(rs) if n > 1 else 0.0)


def _read(p: str) -> list[dict]:
    if not os.path.exists(p):
        return []
    with open(p, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _key(row: dict) -> tuple[str, str]:
    return row["label"], row["symbol"]


def distinct_count(rows: list[dict]) -> int:
    return len({_key(r) for r in rows})


def log_trial(source: str, label: str, symbol: str, split: str, n_trades: int, avg_r: float, sd_r: float,
              note: str = "", file: Optional[str] = None) -> dict:
    """Append one tested idea. Never raises for I/O problems: logging must not break a backtest."""
    p = file or path()
    row = {"ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "source": source,
           "label": label, "symbol": symbol, "split": split, "n_trades": int(n_trades),
           "avg_r": round(avg_r, 4), "sd_r": round(sd_r, 4)}
    try:
        with _lock:
            rows = _read(p)
            known = {_key(r) for r in rows}
            n = len(known | {(label, symbol)})
            t = t_stat(n_trades, avg_r, sd_r)
            b = bar(n)
            row.update({"t_stat": round(t, 3), "trial_no": n, "bar": round(b, 3),
                        "passes": int(n_trades >= MIN_TRADES and t >= b), "note": note})
            os.makedirs(os.path.dirname(p), exist_ok=True)
            new = not os.path.exists(p) or os.path.getsize(p) == 0
            with open(p, "a", newline="", encoding="utf-8") as fh:
                w = csv.DictWriter(fh, fieldnames=FIELDS)
                if new:
                    w.writeheader()
                w.writerow(row)
    except OSError:
        row.setdefault("passes", 0)
    return row


def log_batch(items: list[dict], file: Optional[str] = None) -> list[dict]:
    """Append many ideas with one read and one write (research logs hundreds). Same rules as log_trial.

    Each item: source, label, symbol, split, n_trades, avg_r, sd_r, note (optional)."""
    p = file or path()
    out = []
    try:
        with _lock:
            known = {_key(r) for r in _read(p)}
            ts = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
            for it in items:
                known.add((it["label"], it["symbol"]))
                n, t = len(known), t_stat(it["n_trades"], it["avg_r"], it["sd_r"])
                b = bar(n)
                out.append({"ts": ts, "source": it["source"], "label": it["label"], "symbol": it["symbol"],
                            "split": it["split"], "n_trades": int(it["n_trades"]), "avg_r": round(it["avg_r"], 4),
                            "sd_r": round(it["sd_r"], 4), "t_stat": round(t, 3), "trial_no": n, "bar": round(b, 3),
                            "passes": int(it["n_trades"] >= MIN_TRADES and t >= b), "note": it.get("note", "")})
            os.makedirs(os.path.dirname(p), exist_ok=True)
            new = not os.path.exists(p) or os.path.getsize(p) == 0
            with open(p, "a", newline="", encoding="utf-8") as fh:
                w = csv.DictWriter(fh, fieldnames=FIELDS)
                if new:
                    w.writeheader()
                w.writerows(out)
    except OSError:
        pass
    return out


def log_rs(source: str, label: str, symbol: str, split: str, rs: Iterable[float], note: str = "",
           file: Optional[str] = None) -> dict:
    n, avg, sd = stats_of(rs)
    return log_trial(source, label, symbol, split, n, avg, sd, note, file)


def summary(file: Optional[str] = None) -> dict:
    rows = _read(file or path())
    n = distinct_count(rows)
    passed = [r for r in rows if r.get("passes") == "1"]
    best = max(rows, key=lambda r: float(r["t_stat"]), default=None)
    return {"trials": n, "rows": len(rows), "bar": round(bar(max(n, 1)), 3), "passed": len(passed),
            "best": ({k: best[k] for k in ("label", "symbol", "split", "n_trades", "avg_r", "t_stat")}
                     if best else None),
            "min_trades": MIN_TRADES}


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tail", type=int, default=0, help="also print the last N rows")
    ap.add_argument("--file", default=None)
    a = ap.parse_args(argv)
    s = summary(a.file)
    print(f"Plik: {a.file or path()}")
    print(f"Przetestowanych pomyslow (unikalnych): {s['trials']}  |  aktualny prog t >= {s['bar']} "
          f"i >= {s['min_trades']} transakcji")
    print(f"Wierszy w logu: {s['rows']}, z czego spelnia prog: {s['passed']}")
    if s["best"]:
        b = s["best"]
        print(f"Najwyzsze t w logu: {b['t_stat']} ({b['label']} / {b['symbol']} / {b['split']}, "
              f"n={b['n_trades']}, avgR={b['avg_r']})")
        print("Przypomnienie: najlepszy z wielu prob zawsze wyglada dobrze. Liczy sie tylko wynik na danych, "
              "ktorych nie uzywales do wyboru.")
    if a.tail:
        for r in _read(a.file or path())[-a.tail:]:
            print(f"  {r['ts']} {r['source']:<9} {r['split']:<5} n={r['n_trades']:<5} avgR={r['avg_r']:<8} "
                  f"t={r['t_stat']:<7} {'PASS' if r['passes'] == '1' else '-':<4} {r['label'][:70]}")


if __name__ == "__main__":
    main()
