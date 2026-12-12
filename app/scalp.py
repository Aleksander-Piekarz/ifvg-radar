"""Causal minute-by-minute selector for short-lived radar setups.

The filter observes every candidate.  It only publishes candidates whose
direction has a positive rolling net result, using outcomes known before the
candidate appears.  It does not learn from published alerts only.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable

from .models import Candle, Signal
from .config import Config


@dataclass
class _Pending:
    signal: Signal
    accepted: bool
    mature: bool
    entry_time: int
    entry: float | None = None
    bars: int = 0


class ScalpFilter:
    """Filter closed one-minute candles without using future data."""

    def __init__(self, cfg: Config) -> None:
        self.cost = cfg.scalp_cost
        self.hold = cfg.scalp_hold
        self.min_samples = cfg.scalp_min_samples
        self.window = 50
        if not math.isfinite(self.cost) or self.cost < 0:
            raise ValueError("scalp_cost must be finite and non-negative")
        if self.hold < 1:
            raise ValueError("scalp_hold must be at least 1")
        if not 1 <= self.min_samples <= self.window:
            raise ValueError("scalp_min_samples must be from 1 to 50")
        self._previous_close: float | None = None
        self._previous_time: int | None = None
        self._m5_count = 0
        self._m5_close: float | None = None
        self._complete_m5s = 0
        self._m5_ema: float | None = None
        self._m5_ema_previous: float | None = None
        self._atr: float | None = None
        self._true_ranges: list[float] = []
        self._pending: list[_Pending] = []
        self._results = {"long": [], "short": []}
        self.last_resolved: list[tuple[Signal, dict, bool]] = []
        self._base = {"n": 0, "wins": 0, "net": 0.0}
        self._filtered = {"n": 0, "wins": 0, "net": 0.0}

    @staticmethod
    def _side(signal: Signal) -> int:
        return 1 if signal.direction == "long" else -1

    def _update_m5(self, candle: Candle) -> None:
        if self._previous_time is None or candle.t != self._previous_time + 60:
            self._m5_count = 0
            self._m5_close = None
        self._previous_time = candle.t
        if candle.t % 300 == 0:
            self._m5_count = 1
        elif self._m5_count:
            self._m5_count += 1
        if self._m5_count != 5:
            return
        self._m5_close = candle.c
        self._complete_m5s += 1
        self._m5_ema_previous = self._m5_ema
        self._m5_ema = candle.c if self._m5_ema is None else self._m5_ema + (2 / 21) * (candle.c - self._m5_ema)

    def _update_atr(self, candle: Candle) -> None:
        previous = self._previous_close
        self._previous_close = candle.c
        tr = candle.h - candle.l if previous is None else max(
            candle.h - candle.l, abs(candle.h - previous), abs(candle.l - previous)
        )
        self._true_ranges.append(tr)
        self._true_ranges = self._true_ranges[-14:]
        if self._atr is None:
            if len(self._true_ranges) < 14:
                return
            self._atr = sum(self._true_ranges) / 14
        else:
            self._atr = (self._atr * 13 + tr) / 14

    def _trend_ok(self, signal: Signal) -> bool:
        if (self._complete_m5s < 21 or self._m5_close is None or self._m5_ema_previous is None
                or self._atr is None or self._atr < 4 * self.cost):
            return False
        side = self._side(signal)
        return side * (self._m5_close - self._m5_ema) > 0 and side * (self._m5_ema - self._m5_ema_previous) > 0

    def _decision(self, signal: Signal) -> bool:
        history = self._results[signal.direction]
        if len(history) < self.min_samples or not self._trend_ok(signal):
            return False
        risk = abs(signal.entry - signal.stop)
        benefit = self._side(signal) * (signal.target - signal.entry) - self.cost
        return risk > 0 and benefit > 0 and sum(history) / len(history) > 0

    def _record(self, pending: _Pending, price: float, why: str, t_exit: int) -> None:
        signal = pending.signal
        assert pending.entry is not None
        side = self._side(signal)
        risk = abs(pending.entry - signal.stop)
        gross = side * (price - pending.entry)
        net = gross - self.cost
        outcome = {
            "r": round(gross / risk, 4) if risk else 0.0,
            "net_r": round(net / risk, 4) if risk else 0.0,
            "net": round(net, 6),
            "why": why,
            "t_exit": t_exit,
        }
        history = self._results[signal.direction]
        history.append(net)
        del history[:-self.window]
        for stats in (self._base if pending.mature else None,
                      self._filtered if pending.accepted else None):
            if stats is None:
                continue
            stats["n"] += 1
            stats["wins"] += net > 0
            stats["net"] += net
        self.last_resolved.append((signal, outcome, pending.accepted))

    def _advance(self, candle: Candle) -> None:
        next_pending: list[_Pending] = []
        for pending in self._pending:
            signal, side = pending.signal, self._side(pending.signal)
            if pending.entry is None:
                if candle.t != pending.entry_time:
                    continue
                entry = candle.o
                if (side * (entry - signal.stop) <= 0
                        or side * (entry - signal.target) >= 0):
                    continue
                pending.entry = entry
            pending.bars += 1
            assert pending.entry is not None
            # Stop gaps are filled at the opening price.  When both levels occur
            # inside one candle, stop takes precedence because their order is unknown.
            if side == 1 and candle.o <= signal.stop or side == -1 and candle.o >= signal.stop:
                self._record(pending, candle.o, "sl", candle.t)
            elif side == 1 and candle.o >= signal.target or side == -1 and candle.o <= signal.target:
                self._record(pending, signal.target, "tp", candle.t)
            elif side == 1 and candle.l <= signal.stop or side == -1 and candle.h >= signal.stop:
                self._record(pending, signal.stop, "sl", candle.t)
            elif side == 1 and candle.h >= signal.target or side == -1 and candle.l <= signal.target:
                self._record(pending, signal.target, "tp", candle.t)
            elif pending.bars >= self.hold:
                self._record(pending, candle.c, "time", candle.t)
            else:
                next_pending.append(pending)
        self._pending = next_pending

    def update(self, candle: Candle, candidates: Iterable[Signal]) -> list[Signal]:
        """Advance with one closed M1 candle and return candidates admitted now."""
        self.last_resolved = []
        self._advance(candle)
        self._update_atr(candle)
        self._update_m5(candle)
        accepted = []
        for signal in candidates:
            side = self._side(signal)
            if (side * (signal.entry - signal.stop) <= 0
                    or side * (signal.target - signal.entry) <= 0):
                continue
            mature = len(self._results[signal.direction]) >= self.min_samples
            allow = self._decision(signal)
            self._pending.append(_Pending(signal, allow, mature, signal.t + 60))
            if allow:
                accepted.append(signal)
        return accepted

    @staticmethod
    def _stats(stats: dict) -> dict:
        n = stats["n"]
        return {"n": n, "wins": stats["wins"], "net": round(stats["net"], 6),
                "win_rate": round(stats["wins"] / n, 4) if n else None,
                "mean_net": round(stats["net"] / n, 6) if n else None}

    def summary(self) -> dict:
        return {
            "base": self._stats(self._base),
            "filtered": self._stats(self._filtered),
            "pending": len(self._pending),
            "memory_long": len(self._results["long"]),
            "memory_short": len(self._results["short"]),
            "synthetic": True,
        }
