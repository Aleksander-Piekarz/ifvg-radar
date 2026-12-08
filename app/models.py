from dataclasses import dataclass, field, asdict
from typing import Optional


@dataclass
class Candle:
    t: int  # open time, unix seconds
    o: float
    h: float
    l: float
    c: float
    v: float = 0.0  # base volume
    delta: float = 0.0  # taker buy volume - taker sell volume
    cvd: float = 0.0  # cumulative delta (filled by the engine)
    vwap: float = 0.0  # session VWAP at this candle (filled by the engine)

    def to_json(self) -> dict:
        return {
            "time": self.t, "open": self.o, "high": self.h, "low": self.l, "close": self.c,
            "volume": self.v, "delta": round(self.delta, 4), "cvd": round(self.cvd, 4),
            "vwap": round(self.vwap, 2),
        }


@dataclass
class Zone:
    id: int
    kind: str  # original FVG direction: "bull" | "bear"
    top: float
    bottom: float
    t_start: int  # time of the first candle of the 3-candle pattern
    idx_formed: int  # index of the 3rd candle
    state: str = "fvg"  # fvg | ifvg | done | dead
    direction: Optional[str] = None  # for ifvg: "long" | "short"
    idx_inverted: Optional[int] = None
    t_inverted: Optional[int] = None
    t_end: Optional[int] = None  # when it died / was used

    def to_json(self) -> dict:
        return asdict(self)


@dataclass
class Signal:
    id: int
    zone_id: int
    direction: str  # long | short
    t: int  # time of the retest (signal) candle
    entry: float
    stop: float
    target: float
    rr: float
    zone_top: float
    zone_bottom: float
    flags: dict = field(default_factory=dict)  # delta / cvd_div / absorption / sweep
    target_kind: str = ""  # swing | PDH | PDL
    kind: str = "ifvg"  # ifvg | cisd
    level: float = 0.0  # CISD level (open of the delivery run that got broken)
    t_start: int = 0  # time of the first candle of that run
    tp2: float = 0.0  # ladder exits (0 = single target)
    tp3: float = 0.0

    def to_json(self) -> dict:
        return asdict(self)
