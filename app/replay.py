"""Learning mode: replay history through the same engine and return every candidate setup with its context.

Everything the detector knows is returned (record mode, no gates), so the page can filter by quality
flags and show what a model looks like: the FVG, the CISD level and the run that made it, the POI
that was taken, stop / target and what happened next.
"""
import dataclasses
import datetime as dt
from typing import Optional

from .backtest import load1m, resample
from .config import TF_SECONDS, Config
from .detector import Engine
from .models import Candle
from .research import NY, record_cfg, single_exit

WARMUP_DAYS = 3
MAX_CANDLES = 40000
HOLD = 144


def build(symbol: str, market: str, tf: str, start: dt.date, end: dt.date, cache: str,
          kinds: str = "ifvg,cisd") -> dict:
    if tf not in TF_SECONDS:
        raise ValueError(f"unknown timeframe {tf}")
    if end < start:
        raise ValueError("end before start")
    c1m = load1m(symbol, market, start - dt.timedelta(days=WARMUP_DAYS), end, cache)
    candles = resample(c1m, TF_SECONDS[tf])
    if not candles:
        raise ValueError("no data for this symbol / period")
    t0 = int(dt.datetime.combine(start, dt.time(), dt.timezone.utc).timestamp())
    if sum(1 for c in candles if c.t >= t0) > MAX_CANDLES:
        raise ValueError(f"too many candles (> {MAX_CANDLES}); shorten the period or use a higher timeframe")

    cfg = dataclasses.replace(record_cfg(tf), max_candles=len(candles) + 10, strategies=kinds)
    eng = Engine(cfg)
    index = {}
    sigs = []
    for k, c in enumerate(candles):
        index[c.t] = k
        sigs += [(k, s) for s in eng.add_closed(Candle(c.t, c.o, c.h, c.l, c.c, c.v, c.delta))]

    out_sigs = []
    for k, s in sigs:
        if s.t < t0:
            continue
        j = s.to_json()
        target = s.flags.get("t_pools") or s.target
        j["target"] = target
        risk = abs(s.entry - s.stop)
        if risk > 0:
            r, why, end_k = single_exit(candles, k, dataclasses.replace(s, target=target), HOLD)
            j["outcome"] = {"r": round(r, 2), "why": why, "t_exit": candles[end_k].t}
        out_sigs.append(j)

    vis = [c for c in eng.candles if c.t >= t0]
    zones = [z.to_json() for z in eng.zones if z.state != "ob" and (z.t_end is None or z.t_end >= t0)]
    return {
        "config": {"symbol": symbol, "market": market, "timeframe": tf, "tf_sec": TF_SECONDS[tf], "tz": NY},
        "candles": [c.to_json() for c in vis],
        "zones": zones,
        "signals": out_sigs,
    }


def parse_date(s: str) -> dt.date:
    return dt.date.fromisoformat(s)


def default_range(days: int = 14) -> tuple[dt.date, dt.date]:
    end = dt.datetime.now(dt.timezone.utc).date() - dt.timedelta(days=1)
    return end - dt.timedelta(days=days - 1), end
