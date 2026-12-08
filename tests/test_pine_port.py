import dataclasses
import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.backtest import PINE, ladder_exit
from app.config import Config
from app.detector import Engine
from app.models import Candle, Signal
from test_cisd import build


def ts(y, m, d, h, mi=0, tz="UTC"):
    return int(datetime(y, m, d, h, mi, tzinfo=ZoneInfo(tz)).timestamp())


def test_session_follows_new_york_dst():
    e = Engine(Config(session_tz="America/New_York", sessions="2-11"))
    # 15:30 UTC = 11:30 NY in summer (outside 02-11) but 10:30 NY in winter (inside)
    assert not e._in_session(ts(2026, 7, 15, 15, 30))
    assert e._in_session(ts(2026, 12, 8, 15, 30))
    # the same wall-clock hour in New York is inside in both seasons
    assert e._in_session(ts(2026, 7, 15, 8, tz="America/New_York"))
    assert e._in_session(ts(2026, 12, 8, 8, tz="America/New_York"))


def test_weekend_filter_and_local_day_budget():
    e = Engine(Config(session_tz="America/New_York", no_weekend=True, max_trades_day=1))
    sat = Candle(ts(2026, 12, 5, 10, tz="America/New_York"), 1, 1, 1, 1, 1)
    mon = Candle(ts(2026, 12, 7, 10, tz="America/New_York"), 1, 1, 1, 1, 1)
    assert not e._gate("long", sat) and e._gate("long", mon)
    # 23:30 and 00:30 New York are different local days although only an hour apart
    a = ts(2026, 12, 7, 23, 30, tz="America/New_York")
    assert e._dkey(a) != e._dkey(a + 3600)


def feed(e, rows, t0):
    for k, (o, h, l, c) in enumerate(rows):
        e.add_closed(Candle(t0 + k * 300, o, h, l, c, 10.0, 0.0))


def test_asia_range_freezes_and_records_first_sweep():
    e = Engine(Config(asia_sess="20-24"))
    t0 = ts(2026, 12, 7, 20)
    rows = [(100, 101 + k * 0.1, 99, 100) for k in range(48)]  # 20:00-23:55 UTC
    feed(e, rows, t0)
    assert e.asia_hf is None  # still inside the session
    feed(e, [(100, 100.5, 99.5, 100)], t0 + 48 * 300)  # 00:00 -> session over, range frozen
    assert e.asia_hf == max(r[1] for r in rows) and e.asia_lf == 99
    assert e.asia_hs_idx is None
    feed(e, [(100, 106.0, 99.5, 101)], t0 + 49 * 300)  # takes the Asia high
    assert e.asia_hs and e.asia_hs_idx == e.last_idx and not e.asia_ls


def test_order_block_detected_and_mitigated():
    e = Engine(Config(use_ob=True, ob_disp_atr=1.2))
    t0 = ts(2026, 12, 7, 1)
    flat = [(100, 100.6, 99.4, 100.1)] * 20
    feed(e, flat, t0)
    feed(e, [(100.1, 100.2, 99.0, 99.2)], t0 + 20 * 300)  # last bearish candle = the block
    feed(e, [(99.2, 103.5, 99.1, 103.2)], t0 + 21 * 300)  # displacement, breaks the 5-bar high
    bulls = [z for z in e.obs if z.kind == "bull" and z.state == "ob"]
    assert len(bulls) == 1 and bulls[0].top == 100.2 and bulls[0].bottom == 99.0
    feed(e, [(103, 103, 98.0, 98.5)], t0 + 22 * 300)  # closes below the block -> mitigated
    assert not [z for z in e.obs if z.state == "ob" and z.kind == "bull"]


def test_pools_target_prefers_nearest_including_asia():
    e = Engine(Config(asia_sess="20-24", target_mode="pools"))
    feed(e, [(100, 100.6, 99.4, 100.1)] * 25, ts(2026, 12, 7, 1))
    e.asia_hf, e.asia_hs = 103.0, False
    assert e._target_pools("long", e.last_idx, 100.1) == (103.0, "Asia")
    e.asia_hs = True  # swept -> no longer a target
    assert e._target_pools("long", e.last_idx, 100.1)[0] != 103.0


def sig(direction="long"):
    return Signal(0, -1, direction, 0, 100.0, 99.0, 101.0, 1.0, 0, 0, tp2=102.5, tp3=104.0)


def candles(rows):
    return [Candle(k * 300, o, h, l, c, 1.0) for k, (o, h, l, c) in enumerate(rows)]


def test_ladder_all_targets_in_one_candle():
    cs = candles([(100, 100, 100, 100), (100, 105, 99.5, 104)])
    r, why, _ = ladder_exit(cs, 0, sig(), 10, Config())
    assert why == "tp" and abs(r - (0.4 * 1 + 0.3 * 2.5 + 0.3 * 4)) < 1e-9


def test_ladder_break_even_after_tp1():
    cs = candles([(100, 100, 100, 100), (100, 101.2, 99.9, 100.9), (100.9, 101, 99.8, 100.0)])
    r, why, j = ladder_exit(cs, 0, sig(), 10, Config())
    # TP1 (40%) fills on candle 1, stop moves to entry, candle 2 trades back through entry
    assert why == "be" and abs(r - 0.4) < 1e-9 and j == 2
    r2, why2, _ = ladder_exit(cs, 0, sig(), 10, dataclasses.replace(Config(), move_be=False))
    assert why2 == "timeout" and r2 < 0.4 + 0.6 * 0.01  # stop stays at 99, nothing else happens


def test_ladder_stop_and_timeout():
    cs = candles([(100, 100, 100, 100), (100, 100.5, 98.9, 99.0)])
    assert ladder_exit(cs, 0, sig(), 10, Config())[:2] == (-1.0, "sl")
    cs = candles([(100, 100, 100, 100), (100, 100.5, 99.5, 100.5), (100.5, 100.6, 99.6, 100.5)])
    r, why, _ = ladder_exit(cs, 0, sig(), 2, Config())
    assert why == "timeout" and abs(r - 0.5) < 1e-9


def test_ladder_short_mirror():
    s = Signal(0, -1, "short", 0, 100.0, 101.0, 99.0, 1.0, 0, 0, tp2=97.5, tp3=96.0)
    cs = candles([(100, 100, 100, 100), (100, 100.5, 95.0, 96.0)])
    r, why, _ = ladder_exit(cs, 0, s, 10, Config())
    assert why == "tp" and abs(r - (0.4 * 1 + 0.3 * 2.5 + 0.3 * 4)) < 1e-9


def test_signal_carries_ladder_targets_and_preset_is_valid():
    cfg = Config(strategies="cisd", exit_mode="ladder")
    _, sigs = build(cfg)
    s = sigs[0]
    assert s.tp2 >= s.target and s.tp3 >= s.tp2 > 0
    assert build(Config(strategies="cisd"))[1][0].tp2 == 0.0  # single-target mode unchanged
    dataclasses.replace(Config(), **PINE)  # every preset key must be a real Config field
