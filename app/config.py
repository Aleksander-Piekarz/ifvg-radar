"""Configuration read from environment variables (see .env.example)."""
import os
from dataclasses import dataclass

TF_SECONDS = {"1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600}


def _f(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


def _i(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


def _b(name: str, default: bool) -> bool:
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Config:
    # --- market / feed ---
    symbol: str = os.environ.get("SYMBOL", "BTCUSDT").upper()
    timeframe: str = os.environ.get("TIMEFRAME", "5m")
    market: str = os.environ.get("MARKET", "futures")  # futures | spot
    feed: str = os.environ.get("FEED", "binance")  # binance | mock
    history_candles: int = _i("HISTORY_CANDLES", 1000)
    max_candles: int = _i("MAX_CANDLES", 1500)

    # --- detector ---
    min_fvg_atr: float = _f("MIN_FVG_ATR", 0.3)  # min FVG height as multiple of ATR
    zone_max_age: int = _i("ZONE_MAX_AGE", 150)  # candles a zone stays alive
    retest_window: int = _i("RETEST_WINDOW", 40)  # candles after inversion to wait for retest
    require_sweep: bool = _b("REQUIRE_SWEEP", True)  # sweep of SSL/BSL before inversion
    sweep_lookback: int = _i("SWEEP_LOOKBACK", 40)
    pivot_k: int = _i("PIVOT_K", 3)
    delta_min: float = _f("DELTA_MIN", 0.05)  # |delta|/volume on the retest candle
    abs_vol_mult: float = _f("ABS_VOL_MULT", 1.5)
    of_min: int = _i("OF_MIN", 2)  # how many of 3 order-flow flags are required
    min_rr: float = _f("MIN_RR", 1.5)
    stop_buffer_atr: float = _f("STOP_BUFFER_ATR", 0.1)

    # --- notifications ---
    telegram_token: str = os.environ.get("TELEGRAM_TOKEN", "")
    telegram_chat_id: str = os.environ.get("TELEGRAM_CHAT_ID", "")

    data_dir: str = os.environ.get("DATA_DIR", "./data")

    @property
    def tf_sec(self) -> int:
        return TF_SECONDS[self.timeframe]
