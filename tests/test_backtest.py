import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

from app import backtest
from app.config import Config
from app.feeds import MockFeed
from app.models import Candle
from test_detector import T0, build


def _setup(extra):
    eng, sigs = build()
    base = [Candle(c.t, c.o, c.h, c.l, c.c, c.v, c.delta) for c in eng.candles]
    sig = sigs[0]
    out = list(base)
    for k, (h, l, c) in enumerate(extra, start=len(base)):
        out.append(Candle(T0 + k * 300, 99.7, h, l, c, 10, 0))
    return out, sig


def test_take_profit():
    candles, sig = _setup([(104.5, 99.5, 104.0)])
    tr = backtest.simulate(candles, Config(strategies="ifvg"))
    assert len(tr) == 1 and tr[0].reason == "tp" and abs(tr[0].r - sig.rr) < 0.05


def test_stop_loss():
    candles, sig = _setup([(99.8, 96.0, 96.5)])
    tr = backtest.simulate(candles, Config(strategies="ifvg"))
    assert tr[0].reason == "sl" and -1.1 < tr[0].r < -0.99


def test_tie_goes_to_stop():
    candles, _ = _setup([(104.5, 96.0, 100.0)])  # both SL and TP inside one candle
    assert backtest.simulate(candles, Config(strategies="ifvg"))[0].reason == "sl"


def test_timeout_marks_to_market():
    candles, _ = _setup([(100.5, 99.5, 100.2)] * 5)
    tr = backtest.simulate(candles, Config(strategies="ifvg"), max_hold=3)
    assert tr[0].reason == "timeout" and 0 < tr[0].r < 1


def test_stats():
    t = [backtest.Trade(0, "long", 1, r, "x", {}) for r in (2.0, -1.0, -1.0, 1.0)]
    s = backtest.stats(t)
    assert s["n"] == 4 and s["win%"] == 50.0 and s["totalR"] == 1.0 and s["PF"] == 1.5 and s["maxDD_R"] == 2.0


def test_parse_klines_header_and_microseconds():
    text = ("open_time,open,high,low,close,volume,close_time,qv,count,tb,tbq,ignore\n"
            "1767225600000000,1,2,0.5,1.5,10,0,0,0,7,0,0\n")
    c = backtest.parse_klines_csv(text)
    assert len(c) == 1 and c[0].t == 1767225600 and c[0].delta == 4.0


def test_resample():
    c1 = [Candle(T0 + 60 * i, 10 + i, 11 + i, 9 + i, 10.5 + i, 1, 0.5) for i in range(10)]
    r = backtest.resample(c1, 300)
    assert len(r) == 2 and r[0].o == 10 and r[0].h == 15 and r[0].l == 9 and r[0].c == 14.5
    assert r[0].v == 5 and r[0].delta == 2.5


def test_smoke_on_mock_history():
    cfg = Config(feed="mock", history_candles=2500)
    closed, _ = asyncio.run(MockFeed(cfg).history())
    trades = backtest.simulate(closed, Config(strategies="ifvg"))
    st = backtest.stats(trades)
    assert st["n"] >= 0  # must simply run end-to-end without error
