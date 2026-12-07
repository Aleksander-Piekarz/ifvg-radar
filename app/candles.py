from typing import Optional

from .models import Candle


class CandleBuilder:
    """Builds candles (with delta) from a stream of aggressor-tagged trades."""

    def __init__(self, tf_sec: int):
        self.tf = tf_sec
        self.cur: Optional[Candle] = None
        self.version = 0  # bumped on every change, lets the broadcaster skip idle ticks

    def seed(self, c: Optional[Candle]) -> None:
        self.cur = c
        self.version += 1

    def on_trade(self, ts_ms: int, price: float, qty: float, buyer_is_maker: bool) -> Optional[Candle]:
        """Apply a trade. Returns the previous candle if this trade opened a new one."""
        bucket = (ts_ms // 1000) // self.tf * self.tf
        closed = None
        if self.cur is not None and bucket > self.cur.t:
            closed, self.cur = self.cur, None
        if self.cur is None:
            self.cur = Candle(bucket, price, price, price, price)
        elif bucket < self.cur.t:
            return closed  # late trade from an already closed bucket - ignore
        c = self.cur
        c.h = max(c.h, price)
        c.l = min(c.l, price)
        c.c = price
        c.v += qty
        # buyer_is_maker == True  ->  the SELLER was the aggressor
        c.delta += -qty if buyer_is_maker else qty
        self.version += 1
        return closed
