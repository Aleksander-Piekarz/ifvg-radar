import dataclasses
import os
import random
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import app.research as rs
from app.config import Config
from app.models import Candle, Signal
from test_cisd import build


def flags(**kw):
    f = {"hour": 9, "wd": 1, "dkey": 20260105, "t_ltf": 105.0, "t_pools": 110.0, "b_struct": "long",
         "b_ema": "short", "b_dol": "neutral", "n_liq": 1, "v_shape": True, "disp": True, "delta": True}
    f.update(kw)
    return f


def sig(t=0, fl=None, d="long", entry=100.0, stop=99.0, kind="cisd"):
    return Signal(0, -1, d, t, entry, stop, 105.0, 5.0, 0.0, 0.0, fl or flags(), kind="cisd" if kind == "cisd" else kind)


def variant(**kw):
    base = dict(tf="15m", kinds="both", poi=False, disp=False, sweep=False, of_min=0, sess="", no_weekend=False,
                per_day=0, bias="off", target="ltf", min_rr=1.0, min_risk=0.0, exit="single", tp2=0.0, tp3=0.0,
                be=False, hold=48)
    base.update(kw)
    return rs.Variant(**base)


def test_variants_are_deterministic_and_unique():
    a = rs.sample_variants(80, ["15m", "1h"], seed=3)
    b = rs.sample_variants(80, ["15m", "1h"], seed=3)
    assert a == b and len(set(a)) == len(a) == 80
    assert rs.sample_variants(80, ["15m", "1h"], seed=4) != a


def test_filters():
    s = sig()
    assert rs.passes(variant(), s)
    assert not rs.passes(variant(kinds="ifvg"), s)
    assert not rs.passes(variant(poi=True), sig(fl=flags(n_liq=0)))
    assert not rs.passes(variant(disp=True), sig(fl=flags(v_shape=False)))
    assert not rs.passes(variant(of_min=2), s)  # only the delta flag is on
    assert rs.passes(variant(of_min=1), s)
    assert rs.passes(variant(sess="8-12"), s) and not rs.passes(variant(sess="2-5"), s)
    assert not rs.passes(variant(no_weekend=True), sig(fl=flags(wd=6)))
    assert rs.passes(variant(bias="struct"), s) and not rs.passes(variant(bias="ema"), s)
    assert not rs.passes(variant(bias="dol"), s)
    assert rs.passes(variant(target="pools", min_rr=9.0), s)  # RR to 110 is 10
    assert not rs.passes(variant(target="ltf", min_rr=9.0), s)  # RR to 105 is 5
    assert not rs.passes(variant(min_risk=2.0), s)  # stop is 1% away
    assert not rs.passes(variant(), sig(fl=flags(t_ltf=None)))  # no target in that mode


def candles(rows):
    return [Candle(k * 900, o, h, l, c, 1.0) for k, (o, h, l, c) in enumerate(rows)]


def test_run_variant_exit_and_budget():
    cs = candles([(100, 100, 100, 100)] + [(100, 105.5, 99.5, 105)] * 3 + [(100, 100, 100, 100)] * 4)
    sigs = [(0, sig(t=0)), (2, sig(t=1800)), (5, sig(t=4500, fl=flags(dkey=20260106)))]
    out = rs.run_variant(variant(), sigs, cs, 0.0, 0.0)
    # trade 1 hits TP (+5R) on candle 1, trade 2 (k=2) also, trade 3 (another day, flat candles) times out at 0R
    assert [round(r) for _, r, _ in out] == [5, 5, 0]
    out1 = rs.run_variant(variant(per_day=1), sigs, cs, 0.0, 0.0)
    assert [round(r) for _, r, _ in out1] == [5, 0]  # only the first trade of each day is taken
    costed = rs.run_variant(variant(), sigs[:1], cs, 5.0, 0.0)
    assert abs(costed[0][1] - (5.0 - 2 * 5 / 1e4 * 100 / 1.0)) < 1e-9  # 2 x 5 bps on a 1% stop = 0.1R


def test_ladder_variant_uses_partial_exits():
    cs = candles([(100, 100, 100, 100), (100, 106, 99.5, 105), (105, 106, 104, 105)])
    v = variant(exit="ladder", tp2=2.0, tp3=4.0, be=True, target="ltf")
    out = rs.run_variant(v, [(0, sig())], cs, 0.0, 0.0)
    # TP1 = 105 (5R) 40%, TP2 = max(102, 105) = 105 (5R) 30%, TP3 = max(104, 105) = 105 -> all at 105
    assert abs(out[0][1] - 5.0) < 1e-9


def test_statistics_helpers():
    st = rs.summarize([1.0, -1.0, 2.0, -1.0])
    assert st["n"] == 4 and abs(st["avg"] - 0.25) < 1e-9 and abs(st["pf"] - 1.5) < 1e-9
    assert rs.summarize([])["n"] == 0
    assert rs.noise_ceiling(1.0, 100, 300) > rs.noise_ceiling(1.0, 400, 300) > 0
    assert rs.noise_ceiling(1.0, 100, 300) > rs.noise_ceiling(1.0, 100, 10)
    cs = [Candle(86400 * d, 1, 1, 1, 1, 1) for d in range(101)]
    b = rs.split_bounds(cs)
    assert rs.split_of(86400, b) is None  # warm-up
    assert rs.split_of(86400 * 10, b) == "train" and rs.split_of(86400 * 60, b) == "val"
    assert rs.split_of(86400 * 90, b) == "hold"


def test_recording_pass_keeps_every_candidate_with_context():
    cfg = rs.record_cfg("5m")
    _, sigs = build(cfg)
    assert len(sigs) == 1
    f = sigs[0].flags
    assert {"t_ltf", "t_pools", "hour", "wd", "dkey", "b_struct", "b_ema", "b_dol", "n_liq"} <= set(f)
    assert f["t_ltf"] == 108.0  # nearest unswept swing high
    # gates are NOT applied while recording
    assert build(dataclasses.replace(cfg, sessions="20-21", max_trades_day=1))[1]


def test_end_to_end_on_random_data(monkeypatch, capsys):
    rnd = random.Random(2)
    state = {"p": 100.0}

    def fake1m(sym, market, start, end, cache):
        out, t0 = [], 1_704_067_200  # 2024-01-01 00:00 UTC
        p = state["p"]
        for k in range(150 * 1440):
            o = p
            p = max(1.0, p + rnd.gauss(0, 0.05))
            out.append(Candle(t0 + k * 60, o, max(o, p) + abs(rnd.gauss(0, 0.03)),
                              min(o, p) - abs(rnd.gauss(0, 0.03)), p, 10.0, delta=rnd.gauss(0, 2)))
        return out

    monkeypatch.setattr(rs, "load1m", fake1m)
    rs.main(["--symbols", "BTCUSDT", "--tfs", "1h", "--start", "2024-01-01", "--end", "2024-05-30",
             "--variants", "25", "--min-train-n", "5", "--workers", "1", "--final", "--top", "3"])
    out = capsys.readouterr().out
    assert "TOP" in out and "Wejscia losowe" in out and "HOLDOUT" in out
