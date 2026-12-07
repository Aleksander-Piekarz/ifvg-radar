import asyncio
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import httpx

from app import feeds
from app.config import Config


def test_ws_urls():
    assert feeds.ws_url(Config(market="futures", symbol="BTCUSDT")) == \
        "wss://fstream.binance.com/market/ws/btcusdt@aggTrade"
    assert feeds.ws_url(Config(market="spot", symbol="BTCUSDT")) == \
        "wss://stream.binance.com:9443/ws/btcusdt@aggTrade"


def test_kline_parsing_exact_delta(monkeypatch):
    now = int(time.time() * 1000)
    t0 = now // 300_000 * 300_000
    rows = [
        # closed candle: volume 10, taker buy 7 -> delta = 7 - 3 = +4
        [t0 - 300_000, "100", "102", "99", "101", "10", t0 - 1, "0", 5, "7", "0", "0"],
        # still forming
        [t0, "101", "103", "100", "102", "4", t0 + 299_999, "0", 2, "1", "0", "0"],
    ]
    real = httpx.AsyncClient

    def client(*a, **kw):
        return real(transport=httpx.MockTransport(lambda req: httpx.Response(200, json=rows)))

    monkeypatch.setattr(feeds.httpx, "AsyncClient", client)
    closed, forming = asyncio.run(feeds.BinanceFeed(Config()).history())
    assert len(closed) == 1 and closed[0].delta == 4.0 and closed[0].v == 10.0
    assert forming is not None and forming.delta == 1 - 3  # buy 1, sell 3
