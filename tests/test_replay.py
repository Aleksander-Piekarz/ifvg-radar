import datetime as dt
import os
import random
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest
from fastapi.testclient import TestClient

import app.replay as rp
from app.models import Candle


def fake1m(sym, market, start, end, cache):
    rnd = random.Random(3)
    t0 = int(dt.datetime.combine(start, dt.time(), dt.timezone.utc).timestamp())
    days = (end - start).days + 1
    out, p = [], 100.0
    for k in range(days * 1440):
        o = p
        p = max(1.0, p + rnd.gauss(0, 0.06))
        out.append(Candle(t0 + k * 60, o, max(o, p) + abs(rnd.gauss(0, 0.03)), min(o, p) - abs(rnd.gauss(0, 0.03)),
                          p, 10.0, delta=rnd.gauss(0, 2)))
    return out


@pytest.fixture(autouse=True)
def patch(monkeypatch):
    monkeypatch.setattr(rp, "load1m", fake1m)


def test_build_shape_and_window():
    s, e = dt.date(2026, 3, 10), dt.date(2026, 3, 20)
    d = rp.build("BTCUSDT", "futures", "15m", s, e, "/tmp/x")
    t0 = int(dt.datetime.combine(s, dt.time(), dt.timezone.utc).timestamp())
    assert d["candles"] and d["candles"][0]["time"] >= t0  # warm-up days are not returned
    assert d["signals"], "random walk of 11 days should produce candidates"
    for g in d["signals"]:
        assert g["t"] >= t0 and g["kind"] in ("ifvg", "cisd")
        assert {"hour", "t_pools", "b_struct"} <= set(g["flags"])
        assert g["outcome"]["why"] in ("tp", "sl", "timeout")
    assert {c["time"] for c in d["candles"]} >= {g["t"] for g in d["signals"]}  # every setup is on the chart


def test_kinds_and_errors():
    s, e = dt.date(2026, 3, 10), dt.date(2026, 3, 14)
    d = rp.build("BTCUSDT", "futures", "15m", s, e, "/tmp/x", kinds="cisd")
    assert {g["kind"] for g in d["signals"]} <= {"cisd"}
    with pytest.raises(ValueError):
        rp.build("BTCUSDT", "futures", "7m", s, e, "/tmp/x")
    with pytest.raises(ValueError):
        rp.build("BTCUSDT", "futures", "15m", e, s, "/tmp/x")
    with pytest.raises(ValueError):
        rp.build("BTCUSDT", "futures", "1m", dt.date(2026, 1, 1), dt.date(2026, 3, 1), "/tmp/x")  # too many candles


def test_scalp_lessons_match_live_decisions(monkeypatch):
    import app.main as live
    from app.config import Config

    def config(**kw):
        return Config(scalp_cost=0, scalp_min_samples=2, **kw)

    monkeypatch.setattr(live, "Config", config)
    monkeypatch.setattr(rp, "Config", config)
    day = dt.date(2026, 3, 10)
    bars = fake1m("XAUUSDT", "futures", day, day + dt.timedelta(days=2), "")
    radar = live.State()
    expected = []
    for bar in bars:
        expected.extend(s.id for s in radar.process_closed(bar))
    lesson = rp.scalp_replay(bars, bars[0].t)
    assert expected and expected == [s["id"] for s in lesson["signals"]]
    assert any(s["outcome"] and "net_r" in s["outcome"] for s in lesson["signals"])


def test_api_endpoints(monkeypatch):
    import app.main as m

    async def noop(*a, **k):
        return None
    monkeypatch.setattr(m.State, "run_feed", noop)
    monkeypatch.setattr(m.State, "run_ticks", noop)
    with TestClient(m.app) as c:
        r = c.get("/api/replay", params={"symbol": "xauusdt", "tf": "30m", "start": "2026-03-10", "end": "2026-03-14"})
        assert r.status_code == 200 and r.json()["config"]["symbol"] == "XAUUSDT"
        assert c.get("/api/replay", params={"tf": "9m"}).status_code == 400
        assert c.get("/api/replay", params={"start": "nonsense"}).status_code == 400
        assert c.get("/learn").status_code == 200
