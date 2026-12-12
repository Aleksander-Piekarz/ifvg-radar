"""Learner's journal: what YOU decided on a setup before seeing the radar's plan and the outcome.

One JSON line per answered setup in DATA_DIR/journal.jsonl.  A setup can be answered once: after you
have seen the result a second answer would measure memory, not skill, so it is rejected.

Scoring of a decision against the radar's setup (outcome R is the radar's trade, net of costs when known):
  agree  - you picked the radar's direction: counts as a trade taken, its R is yours
  contra - you picked the opposite direction: not scored as a trade (stop / target differ), shown separately
  skip   - you passed: right if the radar's trade lost, wrong if it won
"""
import csv
import datetime as dt
import io
import json
import math
import os
import statistics
import threading
from typing import Optional

from . import trials

MAX_NOTE = 400
DECISIONS = ("long", "short", "skip")
STRUCTURES = ("up", "down", "range")
SESSIONS = (("Azja 00-07", 0, 7), ("Londyn 07-13", 7, 13), ("NY 13-21", 13, 21), ("poza 21-24", 21, 24))
_lock = threading.Lock()


def path() -> str:
    return os.path.join(os.environ.get("DATA_DIR", "./data"), "journal.jsonl")


def session_of(t: int) -> str:
    h = (int(t) // 3600) % 24
    for name, a, b in SESSIONS:
        if a <= h < b:
            return name
    return SESSIONS[-1][0]


def load(file: Optional[str] = None) -> list[dict]:
    p = file or path()
    out = []
    try:
        with open(p, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        continue  # a half-written line must not take the page down
    except FileNotFoundError:
        pass
    return out


def key_of(e: dict) -> str:
    return f"{e['symbol']}|{e['tf']}|{e['profile']}|{e['t']}|{e['kind']}"


class Duplicate(Exception):
    pass


def add(entry: dict, file: Optional[str] = None) -> dict:
    """Validate, enrich and append. Raises ValueError for bad input and Duplicate for a repeated setup."""
    e = dict(entry)
    if e.get("decision") not in DECISIONS:
        raise ValueError("decision must be long, short or skip")
    if e.get("structure") not in STRUCTURES:
        raise ValueError("structure must be up, down or range")
    if e.get("direction") not in ("long", "short"):
        raise ValueError("direction must be long or short")
    if e.get("auto_structure") not in (*STRUCTURES, None):
        raise ValueError("bad auto_structure")
    conf = int(e.get("confidence", 2))
    if conf not in (1, 2, 3):
        raise ValueError("confidence must be 1..3")
    e["confidence"] = conf
    e["note"] = str(e.get("note") or "")[:MAX_NOTE]
    for k in ("symbol", "tf", "profile", "kind", "grade"):
        e[k] = str(e.get(k) or "")[:24]
    e["t"] = int(e["t"])
    r = e.get("outcome_r")
    e["outcome_r"] = None if r is None or not math.isfinite(float(r)) else round(float(r), 3)
    rr = e.get("rr")
    e["rr"] = None if rr is None or not math.isfinite(float(rr)) else round(float(rr), 2)
    e["flags"] = [str(x)[:20] for x in (e.get("flags") or [])][:20]
    e["session"] = session_of(e["t"])
    e["ts"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    e["key"] = key_of(e)
    e["verdict"] = verdict(e)
    p = file or path()
    with _lock:
        if any(x.get("key") == e["key"] for x in load(p)):
            raise Duplicate(e["key"])
        os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(e, ensure_ascii=False) + "\n")
    return e


def kind_of(e: dict) -> str:
    """agree | contra | skip - relation of the decision to the radar's direction."""
    if e["decision"] == "skip":
        return "skip"
    return "agree" if e["decision"] == e["direction"] else "contra"


def verdict(e: dict) -> Optional[str]:
    """ok / bad for scored decisions, None when the outcome is unknown or the call is 'contra'."""
    r = e.get("outcome_r")
    if r is None:
        return None
    k = kind_of(e)
    if k == "agree":
        return "ok" if r > 0 else "bad"
    if k == "skip":
        return "ok" if r <= 0 else "bad"
    return None


def _mean(xs: list[float]) -> Optional[float]:
    return round(sum(xs) / len(xs), 3) if xs else None


def _group(entries: list[dict], keyf) -> list[dict]:
    g: dict[str, list[dict]] = {}
    for e in entries:
        g.setdefault(keyf(e) or "?", []).append(e)
    rows = []
    for name, es in sorted(g.items()):
        taken = [e["outcome_r"] for e in es if kind_of(e) == "agree" and e.get("outcome_r") is not None]
        scored = [e for e in es if e["verdict"]]
        rows.append({"name": name, "n": len(es), "taken": len(taken), "avg_r": _mean(taken),
                     "hit": round(100 * sum(1 for e in scored if e["verdict"] == "ok") / len(scored))
                     if scored else None, "scored": len(scored)})
    return rows


def reliability(n: int) -> str:
    if n < 30:
        return "za malo (<30): to anegdota, nie statystyka"
    if n < 100:
        return "orientacyjnie (30-99): wynik moze byc przypadkiem"
    return "sensowna proba (100+), ale nadal jeden okres rynku"


def stats(entries: list[dict]) -> dict:
    n = len(entries)
    out: dict = {"n": n, "reliability": reliability(n)}
    scored = [e for e in entries if e.get("verdict")]
    out["scored"] = len(scored)
    out["hit"] = round(100 * sum(1 for e in scored if e["verdict"] == "ok") / len(scored)) if scored else None
    rs_with_outcome = [e["outcome_r"] for e in entries if e.get("outcome_r") is not None]
    out["radar_all_avg_r"] = _mean(rs_with_outcome)  # what 'take every radar setup' would have given
    taken = [e["outcome_r"] for e in entries if kind_of(e) == "agree" and e.get("outcome_r") is not None]
    sd = statistics.stdev(taken) if len(taken) > 1 else 0.0
    out["taken"] = {"n": len(taken), "avg_r": _mean(taken), "total_r": round(sum(taken), 2) if taken else None,
                    "win": round(100 * sum(1 for r in taken if r > 0) / len(taken)) if taken else None,
                    "t": round(trials.t_stat(len(taken), sum(taken) / len(taken), sd), 2) if len(taken) > 1 else None}
    out["selection_edge"] = (round(out["taken"]["avg_r"] - out["radar_all_avg_r"], 3)
                             if taken and rs_with_outcome else None)
    contra = [e for e in entries if kind_of(e) == "contra" and e.get("outcome_r") is not None]
    out["contra"] = {"n": len([e for e in entries if kind_of(e) == "contra"]),
                     "radar_lost": sum(1 for e in contra if e["outcome_r"] <= 0), "known": len(contra)}
    out["skips"] = {"n": len([e for e in entries if kind_of(e) == "skip"]),
                    "right": sum(1 for e in scored if kind_of(e) == "skip" and e["verdict"] == "ok")}
    both = [e for e in entries if e.get("auto_structure")]
    agree_s = [e for e in both if e["structure"] == e["auto_structure"]]
    out["structure"] = {"n": len(both), "agree": len(agree_s),
                        "pct": round(100 * len(agree_s) / len(both)) if both else None}
    out["by_kind"] = _group(entries, lambda e: e["kind"])
    out["by_session"] = _group(entries, lambda e: e["session"])
    out["by_grade"] = _group(entries, lambda e: e["grade"])
    out["by_confidence"] = _group(entries, lambda e: str(e["confidence"]))
    curve, eq = [], 0.0
    for e in entries:
        if kind_of(e) == "agree" and e.get("outcome_r") is not None:
            eq += e["outcome_r"]
            curve.append(round(eq, 2))
    out["curve"] = curve[-300:]
    return out


def to_csv(entries: list[dict]) -> str:
    cols = ["ts", "symbol", "tf", "profile", "t", "kind", "direction", "grade", "session", "decision", "structure",
            "auto_structure", "confidence", "outcome_r", "verdict", "rr", "flags", "note"]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(cols)
    for e in entries:
        w.writerow([";".join(e[c]) if c == "flags" else e.get(c) for c in cols])
    return buf.getvalue()
