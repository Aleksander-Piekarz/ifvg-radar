import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.candles import CandleBuilder
from app.config import Config
from app.detector import Engine
from app.models import Candle

T0 = 1_700_000_000 // 300 * 300


def build(sweep_low=95.8, retest_v=30.0, retest_delta=12.0, inv_close=99.6, mirror=False):
    """Long IFVG setup modelled on the SSL-sweep -> bearish FVG -> inversion -> retest picture."""
    rows = []  # (o, h, l, c, v, delta)
    for i in range(20):  # sideways baseline with a swing low (i=6) and a swing high (i=12)
        o, h, l, c = 99.5, 100.2, 99.0, 99.6
        if i == 6:
            l = 98.0
        if i == 12:
            h = 104.0
        rows.append((o, h, l, c, 10.0, 0.0))
    rows += [
        (100.0, 100.1, 98.8, 99.0, 10, -2),          # 20  c1 of the FVG
        (99.0, 99.0, 96.5, 96.8, 14, -6),            # 21  displacement down
        (96.8, 97.4, 96.0, 97.0, 12, -3),            # 22  c3 -> bearish FVG 97.4..98.8
        (97.0, 98.4, sweep_low, 98.2, 15, 4),        # 23  sweeps the 98.0 swing low and reclaims it
        (98.2, 99.8, 98.0, inv_close, 18, 8),        # 24  closes above 98.8 -> inversion (IFVG)
        (98.9, 99.9, 98.6, 99.7, retest_v, retest_delta),  # 25  retest + rejection
    ]
    eng = Engine(Config(strategies="ifvg", of_min=2, min_rr=1.5, require_sweep=True))
    sigs = []
    for k, (o, h, l, c, v, d) in enumerate(rows):
        if mirror:
            o, h, l, c, d = 200 - o, 200 - l, 200 - h, 200 - c, -d
        sigs += eng.add_closed(Candle(T0 + k * 300, o, h, l, c, v, d))
    return eng, sigs


def test_long_signal_fires():
    eng, sigs = build()
    assert len(sigs) == 1
    s = sigs[0]
    assert s.direction == "long"
    assert s.entry == 99.7 and s.stop < 97.4 and s.target == 104.0 and s.target_kind == "swing"
    assert s.rr >= 1.5
    assert s.flags["sweep"] and s.flags["delta"] and s.flags["absorption"]
    z = next(z for z in eng.zones if z.id == s.zone_id)
    assert z.state == "done" and z.direction == "long" and (z.bottom, z.top) == (97.4, 98.8)


def test_short_mirror_fires():
    eng, sigs = build(mirror=True)
    assert len(sigs) == 1 and sigs[0].direction == "short"
    assert sigs[0].stop > sigs[0].entry > sigs[0].target


def test_no_sweep_no_signal():
    _, sigs = build(sweep_low=98.5)  # never trades below the 98.0 swing low
    assert sigs == []


def test_weak_order_flow_no_signal():
    _, sigs = build(retest_v=9.0, retest_delta=-3.0)
    assert sigs == []


def test_wick_through_does_not_invert():
    eng, sigs = build(inv_close=98.7)  # wicks above 98.8 but closes below -> not an inversion
    assert sigs == []
    z = next(z for z in eng.zones if z.kind == "bear")
    # candle 24 only wicked through; the inversion happens one candle later (25), so there
    # is no retest candle yet and no signal
    assert z.state == "ifvg" and z.idx_inverted == eng.last_idx


def test_candle_builder_delta_and_roll():
    b = CandleBuilder(300)
    base = 1_700_000_100_000
    assert b.on_trade(base, 100, 2, False) is None          # buyer aggressor -> +2
    assert b.on_trade(base + 1000, 101, 1, True) is None    # seller aggressor -> -1
    assert (b.cur.delta, b.cur.v, b.cur.h, b.cur.l) == (1, 3, 101, 100)
    closed = b.on_trade(base + 400_000, 102, 1, False)      # next bucket
    assert closed is not None and closed.delta == 1 and b.cur.t > closed.t


def test_trim_keeps_indices_consistent():
    eng, _ = build()
    eng.cfg.max_candles = 22
    for k in range(26, 40):
        eng.add_closed(Candle(T0 + k * 300, 99.5, 100.2, 99.0, 99.6, 10, 0))
    assert len(eng.candles) == 22 and eng.base == 18
    assert eng.at(eng.last_idx).t == T0 + 39 * 300
