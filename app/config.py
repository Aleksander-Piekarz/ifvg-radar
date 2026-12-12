"""Configuration read from environment variables (see .env.example)."""
import os
from dataclasses import dataclass

TF_SECONDS = {"1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "4h": 14400, "1d": 86400}


def _f(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


def _i(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


def _b(name: str, default: bool) -> bool:
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Config:
    # --- market / feed ---
    symbol: str = os.environ.get("SYMBOL", "XAUUSDT").upper()
    timeframe: str = os.environ.get("TIMEFRAME", "1m")
    market: str = os.environ.get("MARKET", "futures")  # futures | spot
    feed: str = os.environ.get("FEED", "binance")  # binance | mock
    history_candles: int = _i("HISTORY_CANDLES", 1000)
    max_candles: int = _i("MAX_CANDLES", 1500)
    scalp_cost: float = _f("SCALP_COST", 0.30)  # round-trip cost per unit, in quote currency
    scalp_hold: int = _i("SCALP_HOLD", 5)
    scalp_min_samples: int = _i("SCALP_MIN_SAMPLES", 20)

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

    min_risk_pct: float = _f("MIN_RISK_PCT", 0.0)  # skip setups whose stop is closer than this % of price

    # --- strategies ---
    strategies: str = os.environ.get("STRATEGIES", "ifvg,cisd")  # comma separated: ifvg, cisd
    cisd_lookback: int = _i("CISD_LOOKBACK", 20)  # run must make a new extreme vs this many candles
    cisd_max_back: int = _i("CISD_MAX_BACK", 8)  # how many candles back the old delivery may end
    cisd_pool_lookback: int = _i("CISD_POOL_LOOKBACK", 60)  # how far back swing pools count as liquidity
    cisd_min_liq: int = _i("CISD_MIN_LIQ", 1)  # liquidity flags required (swing sweep, PDH/PDL, FVG tap)
    cisd_of_min: int = _i("CISD_OF_MIN", 0)  # order-flow flags required (0 = only recorded)
    cisd_tap_atr: float = _f("CISD_TAP_ATR", 0.25)  # swing level counts as POI if the run ends within this many ATR of it
    cisd_require_disp: bool = _b("CISD_REQUIRE_DISP", True)  # V-shape recovery + displacement are mandatory
    cisd_v_max: int = _i("CISD_V_MAX", 6)  # max candles from the extreme to the CISD close (V, not a slow grind)
    cisd_v_leg_atr: float = _f("CISD_V_LEG_ATR", 1.5)  # min recovery from the extreme, in ATR
    cisd_body_atr: float = _f("CISD_BODY_ATR", 0.8)  # displacement candle: body >= this many ATR

    # --- day-trade mode: higher-timeframe bias, sessions, trade budget, HTF targets ---
    htf_tf: str = os.environ.get("HTF_TF", "4h")
    htf_bias: str = os.environ.get("HTF_BIAS", "off")  # off | struct | ema | dol
    htf_pivot_k: int = _i("HTF_PIVOT_K", 2)  # pivot width on the HTF chart
    htf_ema: int = _i("HTF_EMA", 20)
    sessions: str = os.environ.get("SESSIONS", "")  # UTC hours, e.g. "7-11,13-17" (empty = all day)
    max_trades_day: int = _i("MAX_TRADES_DAY", 0)  # per UTC day, 0 = unlimited
    target_mode: str = os.environ.get("TARGET_MODE", "ltf")  # ltf | htf (RR-aware HTF) | pools (nearest of all pools)
    session_tz: str = os.environ.get("SESSION_TZ", "")  # IANA tz for SESSIONS / ASIA_SESS / day budget (DST aware); empty = UTC
    no_weekend: bool = _b("NO_WEEKEND", False)
    asia_sess: str = os.environ.get("ASIA_SESS", "")  # local hours of the accumulation range, e.g. "20-24"
    htf_pools: bool = _b("HTF_POOLS", False)  # HTF pivots are liquidity pools (grab + targets)
    use_ob: bool = _b("USE_OB", False)  # order blocks count as POI
    ob_disp_atr: float = _f("OB_DISP_ATR", 1.2)
    exit_mode: str = os.environ.get("EXIT_MODE", "single")  # single | ladder (TP1/TP2/TP3 + break-even)
    tp2_r: float = _f("TP2_R", 2.5)
    tp3_r: float = _f("TP3_R", 4.0)
    tp_q1: int = _i("TP_Q1", 40)  # % of the position closed at TP1
    tp_q2: int = _i("TP_Q2", 30)
    move_be: bool = _b("MOVE_BE", True)

    record: bool = False  # research mode: emit every candidate with all features, gates are applied later

    # --- notifications / integrations ---
    telegram_token: str = os.environ.get("TELEGRAM_TOKEN", "")
    telegram_chat_id: str = os.environ.get("TELEGRAM_CHAT_ID", "")

    webhook_url: str = os.environ.get("WEBHOOK_URL", "")
    webhook_secret: str = os.environ.get("WEBHOOK_SECRET", "")  # HMAC-SHA256 of the body -> X-Signature
    api_key: str = os.environ.get("API_KEY", "")  # protects /api/signals (header X-API-Key)

    data_dir: str = os.environ.get("DATA_DIR", "./data")

    @property
    def gold_scalping(self) -> bool:
        return (self.symbol, self.timeframe, self.market) == ("XAUUSDT", "1m", "futures")

    @property
    def tf_sec(self) -> int:
        return TF_SECONDS[self.timeframe]
