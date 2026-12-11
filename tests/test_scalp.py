import sys, os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.config import Config
from app.models import Candle, Signal
from app.scalp import ScalpFilter


T0 = 1_700_000_000 // 60 * 60


def candle(i, o=100, h=101, l=99, c=100):
    return Candle(T0 + i * 60, o, h, l, c, 1)


def signal(i, direction="long", entry=100, stop=99, target=102):
    return Signal(i, -1, direction, T0 + i * 60, entry, stop, target, 2, 0, 0)


def prepared():
    cfg = Config()
    cfg.scalp_cost, cfg.scalp_hold, cfg.scalp_min_samples, cfg.scalp_window = .1, 2, 1, 50
    f = ScalpFilter(cfg)
    for i in range(110):
        # enough completed M5 candles with an upward EMA and usable minute ATR
        f.update(candle(i, 100 + i * .1, 101.1 + i * .1, 99.9 + i * .1, 100.8 + i * .1), [])
    f._results["long"] = [.2]
    return f


def test_admits_only_after_causal_trend_and_history():
    f = prepared()
    out = f.update(candle(110, 111, 112, 110, 111.5), [signal(110, entry=111, stop=110, target=113)])
    assert len(out) == 1


def test_no_history_never_admits_and_is_excluded_from_comparison():
    f = prepared()
    f._results["long"] = []
    assert f.update(candle(110, 111, 112, 110, 111.5), [signal(110, entry=111, stop=110, target=113)]) == []
    f.update(candle(111, 111.5, 113, 111.3, 112), [])
    assert f.summary()["base"]["n"] == 0
    assert f.summary()["filtered"]["n"] == 0


def test_stop_precedes_target_and_gap_uses_open():
    f = prepared()
    f.update(candle(110, 111, 112, 110, 111.5), [signal(110, entry=111, stop=110, target=112)])
    f.update(candle(111, 111, 112.5, 99.5, 111), [])
    _s, outcome, admitted = f.last_resolved[0]
    assert admitted and outcome["why"] == "sl" and outcome["net"] == -1.1


def test_timeout_deducts_cost_once():
    f = prepared()
    f.update(candle(110, 111, 112, 110, 111.5), [signal(110, entry=111, stop=109, target=115)])
    f.update(candle(111, 111, 111.5, 110.8, 111.2), [])
    f.update(candle(112, 111.2, 111.4, 111, 111.4), [])
    _s, outcome, _admitted = f.last_resolved[0]
    assert outcome["why"] == "time"
    assert outcome["net"] == .3


def test_target_gap_exits_before_later_intrabar_stop():
    f = prepared()
    f.update(candle(110, 111, 112, 110, 111.5), [signal(110, entry=111, stop=109, target=112)])
    f.update(candle(111, 111, 111.5, 110.8, 111.2), [])
    f.update(candle(112, 112.5, 113, 108.5, 110), [])
    _s, outcome, _admitted = f.last_resolved[0]
    assert outcome["why"] == "tp"


def test_invalid_scalp_config_is_rejected():
    cfg = Config()
    cfg.scalp_cost = -1
    try:
        ScalpFilter(cfg)
    except ValueError:
        pass
    else:
        raise AssertionError("negative cost should not be accepted")
