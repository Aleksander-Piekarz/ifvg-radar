import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.config import Config
from app.detector import Engine
from app.models import Candle

# 01:00 UTC of some day: the whole scenario stays inside one UTC day, so there is no "previous day" (PDH/PDL)
T1 = 1_700_000_000 // 86400 * 86400 + 3600


def build(cfg=None, break_close=100.5, mirror=False, pivot_low=98.0, pre=None):
    """Long CISD: swing low (98.0) is swept by a bearish run whose first candle opened at 100.0;
    a later candle closes above 100.0 -> change in the state of delivery."""
    rows = []  # (o, h, l, c, v, delta)
    for i in range(20):
        o, h, l, c = 99.5, 100.2, 99.0, 99.6
        if i == 6:
            l = pivot_low
        if i == 12:
            h = 108.0  # unswept swing high = target
        rows.append((o, h, l, c, 10.0, 0.0))
    rows += [
        (100.0, 100.1, 99.0, 99.2, 10, -2),   # 20  first candle of the bearish run  -> CISD level = 100.0
        (99.2, 99.3, 97.4, 97.6, 14, -6),     # 21  sweeps the 98.0 swing low
        (97.6, 97.7, 96.8, 97.0, 12, -3),     # 22  run extreme 96.8
        (97.0, 98.0, 96.9, 97.9, 15, 4),      # 23  bullish, still below the level
        (97.9, 100.8, 97.8, break_close, 30, 12),  # 24  body close above 100.0 = CISD
    ]
    eng = Engine(cfg or Config(strategies="cisd"))
    if pre:
        pre(eng)
    sigs = []
    for k, (o, h, l, c, v, d) in enumerate(rows):
        if mirror:
            o, h, l, c, d = 200 - o, 200 - l, 200 - h, 200 - c, -d
        sigs += eng.add_closed(Candle(T1 + k * 300, o, h, l, c, v, d))
    return eng, sigs


def test_long_cisd_fires_with_liquidity_context():
    eng, sigs = build()
    assert len(sigs) == 1
    s = sigs[0]
    assert s.kind == "cisd" and s.direction == "long"
    assert s.level == 100.0 and s.t_start == T1 + 20 * 300
    assert s.entry == 100.5 and s.stop < 96.8 and s.target == 108.0
    assert s.flags["swept_swing"] and not s.flags["swept_pd"] and s.flags["n_liq"] == 1
    assert s.rr >= 1.5


def test_short_mirror():
    _, sigs = build(mirror=True)
    assert len(sigs) == 1 and sigs[0].direction == "short" and sigs[0].kind == "cisd"
    assert sigs[0].stop > sigs[0].entry > sigs[0].target


def test_wick_above_level_is_not_enough():
    _, sigs = build(break_close=99.9)  # high is above 100.0 but the body closes below it
    assert sigs == []


def test_liquidity_filter():
    _, sigs = build(Config(strategies="cisd", cisd_min_liq=2))  # only 1 liquidity flag exists
    assert sigs == []
    _, sigs = build(Config(strategies="cisd", cisd_min_liq=0, cisd_of_min=0))
    assert len(sigs) == 1  # without the filter it still fires


def test_no_sweep_when_pivot_is_deeper_than_the_run():
    # swing low at 95.0 is not taken by a run that bottoms at 96.8 -> no liquidity flag, and
    # the run is not a new low versus the lookback either
    _, sigs = build(pivot_low=95.0)
    assert sigs == []


def test_order_flow_requirement():
    _, sigs = build(Config(strategies="cisd", cisd_of_min=3))  # needs delta + cvd_div + absorption
    assert sigs == []
    _, sigs = build(Config(strategies="cisd", cisd_of_min=1))  # delta ratio is clearly positive
    assert len(sigs) == 1 and sigs[0].flags["delta"]


def test_min_risk_pct_filter():
    _, sigs = build(Config(strategies="cisd", min_risk_pct=50.0))
    assert sigs == []


def test_strategy_switch():
    _, sigs = build(Config(strategies="ifvg"))
    assert sigs == []


def test_poi_is_mandatory():
    # a bearish run that does not touch any swing / PDH-PDL / FVG is not a CISD setup
    _, sigs = build(Config(strategies="cisd", cisd_min_liq=1, cisd_tap_atr=0.0), pivot_low=95.0)
    assert sigs == []


def test_tap_of_swing_counts_as_poi():
    # swing low at 96.7 is not swept (run bottoms at 96.8) but the run ends right at it
    _, sigs = build(pivot_low=96.7)
    assert len(sigs) == 1
    f = sigs[0].flags
    assert f["at_swing"] and not f["swept_swing"] and f["n_liq"] == 1


def test_v_shape_and_displacement_flags():
    _, sigs = build()
    f = sigs[0].flags
    assert f["v_shape"] and f["disp"] and f["v_bars"] == 2 and f["v_leg_atr"] >= 1.5


def test_slow_recovery_is_not_a_v():
    _, sigs = build(Config(strategies="cisd", cisd_v_max=1))  # extreme was 2 candles before the break
    assert sigs == []
    _, sigs = build(Config(strategies="cisd", cisd_v_max=1, cisd_require_disp=False))
    assert len(sigs) == 1  # switch off -> fires again


def test_no_displacement_no_signal():
    _, sigs = build(Config(strategies="cisd", cisd_body_atr=9.0))  # no candle with such a body, no new FVG
    assert sigs == []


def test_webhook_signature_and_format():
    import asyncio
    import hashlib
    import hmac
    import json
    from unittest import mock

    from app import notify

    _, sigs = build()
    cfg = Config(webhook_url="http://x/hook", webhook_secret="sek")
    sent = {}

    class Cli:
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, url, content, headers):
            sent.update(url=url, content=content, headers=headers)

    with mock.patch.object(notify.httpx, "AsyncClient", lambda **k: Cli()):
        asyncio.run(notify.send_webhook(cfg, sigs[0]))
    exp = hmac.new(b"sek", sent["content"], hashlib.sha256).hexdigest()
    assert sent["headers"]["X-Signature"] == exp
    assert json.loads(sent["content"])["signal"]["kind"] == "cisd"
    assert "CISD" in notify.format_signal(cfg, sigs[0])


# ------------------------------------------------------------------ day-trade mode
def htf_candles(highs, lows, t0=T1 - 20 * 86400, step=14400):
    return [Candle(t0 + k * step, (h + l) / 2, h, l, (h + l) / 2, 1.0) for k, (h, l) in enumerate(zip(highs, lows))]


def test_sessions_window():
    e = Engine(Config(sessions="7-11,13-17"))
    day = 1_700_000_000 // 86400 * 86400
    assert e._in_session(day + 8 * 3600) and not e._in_session(day + 11 * 3600) and e._in_session(day + 13 * 3600)
    assert Engine(Config())._in_session(day + 3 * 3600)  # empty = all day


def test_struct_bias():
    e = Engine(Config(htf_bias="struct"))
    e.htf = htf_candles([10, 11, 14, 11, 10, 11, 16, 11, 10, 11, 13, 11],
                        [9, 9, 10, 9, 7, 9, 10, 9, 8, 9, 10, 9])
    assert e.bias() == "long"  # HH + HL
    e.htf = htf_candles([14, 15, 17, 15, 13, 14, 16, 13, 12, 13, 14, 12],
                        [12, 12, 12, 11, 9, 11, 12, 10, 7, 10, 11, 10])
    assert e.bias() == "short"  # LH + LL
    e.htf = htf_candles([10, 11, 12], [8, 9, 10])
    assert e.bias() == "neutral"  # not enough pivots


def test_ema_bias():
    e = Engine(Config(htf_bias="ema", htf_ema=5))
    up = [10 + k for k in range(12)]
    e.htf = htf_candles([x + 1 for x in up], [x - 1 for x in up])
    assert e.bias() == "long"
    e.htf = htf_candles([x + 1 for x in up[::-1]], [x - 1 for x in up[::-1]])
    assert e.bias() == "short"


def test_dol_bias():
    e = Engine(Config(htf_bias="dol"))
    d0 = 1_700_000_000 // 86400 * 86400
    # yesterday range 100-110, today dips to 98 (sell side taken) without taking 110 -> long
    e.candles = [Candle(d0 + 3600, 105, 110, 100, 105, 1), Candle(d0 + 86400 + 3600, 101, 102, 98, 101, 1)]
    assert e.bias() == "long"
    e.candles[1] = Candle(d0 + 86400 + 3600, 109, 112, 108, 109, 1)
    assert e.bias() == "short"
    e.candles[1] = Candle(d0 + 86400 + 3600, 105, 111, 98, 105, 1)
    assert e.bias() == "neutral"  # both sides taken


def test_bias_blocks_wrong_direction():
    # long CISD scenario + bearish HTF structure -> blocked; bullish -> allowed
    up = lambda e: setattr(e, "htf", htf_candles([10, 11, 14, 11, 10, 11, 16, 11, 10, 11, 13, 11], [9, 9, 10, 9, 7, 9, 10, 9, 8, 9, 10, 9]))
    dn = lambda e: setattr(e, "htf", htf_candles([14, 15, 17, 15, 13, 14, 16, 13, 12, 13, 14, 12], [12, 12, 12, 11, 9, 11, 12, 10, 7, 10, 11, 10]))
    cfg = Config(strategies="cisd", htf_bias="struct")
    assert len(build(cfg, pre=up)[1]) == 1
    assert build(cfg, pre=dn)[1] == []


def test_trade_budget_per_day():
    e = Engine(Config(max_trades_day=1))
    c = Candle(T1, 1, 1, 1, 1, 1)
    assert e._gate("long", c)
    e._day_count[T1 // 86400] = 1
    assert not e._gate("long", c)
    assert e._gate("long", Candle(T1 + 86400, 1, 1, 1, 1, 1))  # next day is a fresh budget
    _, sigs = build(Config(strategies="cisd", max_trades_day=1))
    assert len(sigs) == 1


def test_htf_target_needs_rr_and_unswept_level():
    # an unswept HTF swing high at 109 exists -> target found; without it there is nothing to aim at
    pivot = lambda e: setattr(e, "htf", htf_candles([100, 101, 109, 101, 100], [98, 99, 100, 99, 98]))
    cfg = Config(strategies="cisd", target_mode="htf")
    _, sigs = build(cfg, pre=pivot)
    assert len(sigs) == 1 and sigs[0].target == 109.0 and sigs[0].target_kind == "htf-swing"
    assert build(cfg)[1] == []
    _, far = build(Config(strategies="cisd", target_mode="htf", min_rr=3.0), pre=pivot)
    assert far == []  # RR of 109 is ~2.2, below the demanded 3
