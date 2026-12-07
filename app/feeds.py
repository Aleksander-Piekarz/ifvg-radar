"""Market data feeds.

A feed offers:
  history()  -> (closed candles, forming candle | None)   bootstrap
  trades()   -> async iterator of (ts_ms, price, qty, buyer_is_maker); yields None after a
                reconnect so the caller can resync from history().
"""
import asyncio
import json
import logging
import math
import random
import time
from typing import AsyncIterator, Optional

import httpx
import websockets

from .candles import CandleBuilder
from .config import Config
from .models import Candle

log = logging.getLogger("feed")

KLINES = {
    "futures": "https://fapi.binance.com/fapi/v1/klines",
    "spot": "https://api.binance.com/api/v3/klines",
}


def ws_url(cfg: Config) -> str:
    s = cfg.symbol.lower()
    if cfg.market == "futures":
        # Since 2026-03 USD-M futures routes streams by path: aggTrade lives under /market.
        return f"wss://fstream.binance.com/market/ws/{s}@aggTrade"
    return f"wss://stream.binance.com:9443/ws/{s}@aggTrade"


class BinanceFeed:
    def __init__(self, cfg: Config):
        self.cfg = cfg

    async def history(self) -> tuple[list[Candle], Optional[Candle]]:
        params = {"symbol": self.cfg.symbol, "interval": self.cfg.timeframe,
                  "limit": min(self.cfg.history_candles, 1500)}
        async with httpx.AsyncClient(timeout=20) as cli:
            r = await cli.get(KLINES[self.cfg.market], params=params)
            r.raise_for_status()
            rows = r.json()
        now_ms = int(time.time() * 1000)
        closed, forming = [], None
        for k in rows:
            # kline: [openTime, o, h, l, c, vol, closeTime, quoteVol, trades, takerBuyBase, ...]
            vol, taker_buy = float(k[5]), float(k[9])
            c = Candle(int(k[0]) // 1000, float(k[1]), float(k[2]), float(k[3]), float(k[4]),
                       vol, delta=2 * taker_buy - vol)  # exact: buy - (vol - buy)
            if int(k[6]) < now_ms:
                closed.append(c)
            else:
                forming = c
        return closed, forming

    async def trades(self) -> AsyncIterator[Optional[tuple]]:
        url = ws_url(self.cfg)
        backoff = 1
        first = True
        while True:
            try:
                async with websockets.connect(url, ping_interval=20, ping_timeout=20) as ws:
                    log.info("connected: %s", url)
                    backoff = 1
                    if not first:
                        yield None  # resync marker
                    first = False
                    async for raw in ws:
                        m = json.loads(raw)
                        if m.get("e") == "aggTrade":
                            yield (int(m["T"]), float(m["p"]), float(m["q"]), bool(m["m"]))
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("ws error: %r - reconnect in %ss", e, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30)
                first = False


class MockFeed:
    """Synthetic BTC-like market so the UI/detector can be exercised without exchange access.
    Simulated time runs MOCK_SPEED times faster than the wall clock."""

    def __init__(self, cfg: Config, speed: float = 60.0, seed: int = 7):
        self.cfg = cfg
        self.speed = speed
        self.rng = random.Random(seed)
        self.price = 91_000.0
        self.vol = 0.00025
        self.sim_t = time.time()
        self.impulse = 0
        self.impulse_dir = 0

    def _step(self, dt: float) -> tuple:
        r = self.rng
        self.sim_t += dt
        self.vol = min(max(self.vol * math.exp(r.gauss(0, 0.05)), 0.00008), 0.0012)
        if self.impulse == 0 and r.random() < 0.012:
            self.impulse, self.impulse_dir = r.randint(3, 9), r.choice((-1, 1))
        ret = r.gauss(0, self.vol)
        if self.impulse:
            ret += self.impulse_dir * self.vol * 3.5
            self.impulse -= 1
        self.price *= 1 + ret
        p_buy = 0.5 + 0.35 * math.tanh(ret / self.vol)
        buyer_is_maker = r.random() >= p_buy
        qty = round(r.lognormvariate(-2.2, 1.0), 4)
        return int(self.sim_t * 1000), round(self.price, 1), qty, buyer_is_maker

    async def history(self) -> tuple[list[Candle], Optional[Candle]]:
        tf = self.cfg.tf_sec
        n = self.cfg.history_candles
        self.sim_t = (int(time.time()) // tf) * tf - n * tf
        b = CandleBuilder(tf)
        closed = []
        end = (int(time.time()) // tf) * tf
        while self.sim_t < end:
            c = b.on_trade(*self._step(5.0))
            if c:
                closed.append(c)
        # the in-progress candle is handed back as forming; live simulation continues from here
        return closed, b.cur

    async def trades(self) -> AsyncIterator[Optional[tuple]]:
        while True:
            yield self._step(0.25 * self.speed)
            await asyncio.sleep(0.25)


def make_feed(cfg: Config):
    return MockFeed(cfg) if cfg.feed == "mock" else BinanceFeed(cfg)
