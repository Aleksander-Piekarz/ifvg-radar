"""FVG -> IFVG -> retest detector with order-flow confirmation.

Everything runs on *closed* candles. Indices are absolute (they keep growing),
`self.base` is the absolute index of candles[0] so old candles can be trimmed.

Long setup (mirror image for short):
  1. a bearish FVG forms (high[i] < low[i-2]);
  2. a candle CLOSES above the top of that FVG -> the zone is inverted (IFVG) and
     becomes support;
  3. (optional) before the inversion a sell-side liquidity pool (swing low) was swept;
  4. price comes back into the IFVG and gets rejected (retest candle: touches the zone,
     closes bullish above the zone midpoint);
  5. order flow on the retest candle: >= OF_MIN of {delta, cvd_div, absorption};
  6. target = nearest unswept swing high / PDH above entry, RR >= MIN_RR.

CISD (Change In State of Delivery, per the MTF material) - long, mirrored for short:
  1. take the most recent run of bearish candles (the old "delivery"); the CISD level is the OPEN of
     the first candle of that run;
  2. the run made a new low versus the last CISD_LOOKBACK candles;
  3. a candle CLOSES (body) above the level for the first time -> CISD, enter at that close;
  4. POI (>= CISD_MIN_LIQ flags): the run's low grabbed liquidity (swept a swing low / PDL and came
     back), tapped a swing low, or tapped an unfilled bullish FVG;
  5. V-shape recovery with displacement (CISD_REQUIRE_DISP): the CISD close is at most CISD_V_MAX
     candles after the extreme, >= CISD_V_LEG_ATR ATR above it, and a big-body candle (or a new
     bullish FVG) sits in the recovery;
  6. stop beyond the run's extreme, target = next unswept liquidity, RR >= MIN_RR.
"""
from datetime import datetime, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from .config import TF_SECONDS, Config
from .models import Candle, Signal, Zone


class Engine:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.candles: list[Candle] = []
        self.base = 0
        self.zones: list[Zone] = []
        self.signals: list[Signal] = []
        self._zid = 0
        self._sid = 0
        # session VWAP accumulators (reset at 00:00 UTC)
        self._vw_day = None
        self._vw_pv = 0.0
        self._vw_v = 0.0
        # higher-timeframe aggregation (closed HTF candles only) and daily trade budget
        self.htf: list[Candle] = []
        self._hcur: Optional[Candle] = None
        self._day_count: dict[int, int] = {}
        self._tz = ZoneInfo(cfg.session_tz) if cfg.session_tz else None
        self._lc: dict[int, tuple[int, int, int]] = {}
        # Asia accumulation range (frozen high/low + index of the first sweep)
        self._asia_in = False
        self.asia_h = self.asia_l = self.asia_hf = self.asia_lf = None
        self.asia_hs_idx = self.asia_ls_idx = None
        self.asia_hs = self.asia_ls = False
        self.obs: list[Zone] = []  # order blocks (not shown in the UI)

    # ------------------------------------------------------------------ helpers
    @property
    def last_idx(self) -> int:
        return self.base + len(self.candles) - 1

    def at(self, i: int) -> Candle:
        return self.candles[i - self.base]

    def atr(self, i: int, n: int = 14) -> float:
        lo = max(self.base + 1, i - n + 1)
        trs = []
        for j in range(lo, i + 1):
            c, p = self.at(j), self.at(j - 1)
            trs.append(max(c.h - c.l, abs(c.h - p.c), abs(c.l - p.c)))
        return sum(trs) / len(trs) if trs else 0.0

    def _pivot_low(self, p: int) -> bool:
        k = self.cfg.pivot_k
        if p - k < self.base or p + k > self.last_idx:
            return False
        v = self.at(p).l
        return all(self.at(j).l > v for j in range(p - k, p + k + 1) if j != p)

    def _pivot_high(self, p: int) -> bool:
        k = self.cfg.pivot_k
        if p - k < self.base or p + k > self.last_idx:
            return False
        v = self.at(p).h
        return all(self.at(j).h < v for j in range(p - k, p + k + 1) if j != p)

    # --------------------------------------------------------------------- vwap
    def vwap_preview(self, c: Candle) -> float:
        """VWAP including candle `c` without mutating state (used for the forming candle)."""
        day = c.t // 86400
        pv, v = (self._vw_pv, self._vw_v) if day == self._vw_day else (0.0, 0.0)
        pv += (c.h + c.l + c.c) / 3 * c.v
        v += c.v
        return pv / v if v > 0 else c.c

    def _vwap_commit(self, c: Candle) -> float:
        day = c.t // 86400
        if day != self._vw_day:
            self._vw_day, self._vw_pv, self._vw_v = day, 0.0, 0.0
        self._vw_pv += (c.h + c.l + c.c) / 3 * c.v
        self._vw_v += c.v
        return self._vw_pv / self._vw_v if self._vw_v > 0 else c.c

    # ------------------------------------------------------------------- levels
    def levels(self, forming: Optional[Candle] = None) -> dict:
        if not self.candles:
            return {"pdh": None, "pdl": None}
        cur = self.candles[-1].t // 86400
        prev = [c for c in self.candles if c.t // 86400 == cur - 1]
        if not prev:
            return {"pdh": None, "pdl": None}
        return {"pdh": max(c.h for c in prev), "pdl": min(c.l for c in prev)}

    # ------------------------------------------------------------------ main entry
    def add_closed(self, c: Candle) -> list[Signal]:
        prev = self.candles[-1] if self.candles else None
        c.cvd = (prev.cvd if prev else 0.0) + c.delta
        c.vwap = self._vwap_commit(c)
        self.candles.append(c)
        i = self.last_idx
        self._htf_update(c)
        self._asia_update(c, i)
        self._ob_update(i)

        new_signals: list[Signal] = []
        if i - self.base >= 2:
            new_signals = self._update_zones(i)
            self._detect_fvg(i)
            if "cisd" in self.cfg.strategies:
                new_signals += self._cisd(i)
            new_signals = self._apply_budget(c, new_signals)

        # trim memory
        extra = len(self.candles) - self.cfg.max_candles
        if extra > 0:
            del self.candles[:extra]
            self.base += extra
            self.zones = [z for z in self.zones if z.state in ("fvg", "ifvg") or (z.t_end or 0) >= self.candles[0].t]
            self.signals = [s for s in self.signals if s.t >= self.candles[0].t]
        return new_signals

    # ------------------------------------------------------------ day-trade gates
    def _htf_update(self, c: Candle) -> None:
        sec = TF_SECONDS[self.cfg.htf_tf]
        b = c.t // sec * sec
        cur = self._hcur
        if cur is None or cur.t != b:
            if cur is not None:
                self.htf.append(cur)
                del self.htf[:-800]
            self._hcur = Candle(b, c.o, c.h, c.l, c.c, c.v)
        else:
            cur.h, cur.l, cur.c, cur.v = max(cur.h, c.h), min(cur.l, c.l), c.c, cur.v + c.v

    def _htf_pivots(self) -> tuple[list[tuple[int, float]], list[tuple[int, float]]]:
        """Confirmed pivot highs / lows of the closed HTF candles: lists of (index, price)."""
        k, h = self.cfg.htf_pivot_k, self.htf
        hi, lo = [], []
        for p in range(k, len(h) - k):
            w = h[p - k:p + k + 1]
            if h[p].h == max(x.h for x in w) and sum(1 for x in w if x.h == h[p].h) == 1:
                hi.append((p, h[p].h))
            if h[p].l == min(x.l for x in w) and sum(1 for x in w if x.l == h[p].l) == 1:
                lo.append((p, h[p].l))
        return hi, lo

    def bias(self, mode: Optional[str] = None) -> str:
        """'long' | 'short' | 'neutral' from CLOSED higher-timeframe data only (no look-ahead)."""
        mode = mode or self.cfg.htf_bias
        if mode == "off":
            return "any"
        if mode == "struct":
            hi, lo = self._htf_pivots()
            if len(hi) < 2 or len(lo) < 2:
                return "neutral"
            up = hi[-1][1] > hi[-2][1] and lo[-1][1] > lo[-2][1]
            dn = hi[-1][1] < hi[-2][1] and lo[-1][1] < lo[-2][1]
            return "long" if up else "short" if dn else "neutral"
        if mode == "ema":
            n = self.cfg.htf_ema
            if len(self.htf) < n:
                return "neutral"
            k = 2 / (n + 1)
            ema = self.htf[0].c
            for x in self.htf[1:]:
                ema += k * (x.c - ema)
            last = self.htf[-1].c
            return "long" if last > ema else "short" if last < ema else "neutral"
        if mode == "dol":  # draw on liquidity: one side of yesterday's range taken, the other one is the draw
            lv = self.levels()
            if not (lv["pdh"] and lv["pdl"]):
                return "neutral"
            day = self.candles[-1].t // 86400
            today = [x for x in self.candles if x.t // 86400 == day]
            hi, lo = max(x.h for x in today), min(x.l for x in today)
            if lo < lv["pdl"] and hi < lv["pdh"]:
                return "long"
            if hi > lv["pdh"] and lo > lv["pdl"]:
                return "short"
            return "neutral"
        return "any"

    def _local(self, t: int) -> tuple[int, int, int]:
        """(hour, weekday 0=Mon, date key) in SESSION_TZ (UTC when empty); cached per quarter hour."""
        key = t // 900
        v = self._lc.get(key)
        if v is None:
            d = datetime.fromtimestamp(t, self._tz or timezone.utc)
            v = (d.hour, d.weekday(), d.year * 10000 + d.month * 100 + d.day)
            self._lc[key] = v
        return v

    def _dkey(self, t: int) -> int:
        return self._local(t)[2] if self._tz else t // 86400

    @staticmethod
    def _in_hours(spec: str, h: int) -> bool:
        for part in spec.split(","):
            a, _, b = part.strip().partition("-")
            if not (a and b):
                continue
            a, b = int(a), int(b) or 24
            if (a <= h < b) if a < b else (h >= a or h < b):
                return True
        return False

    def _in_session(self, t: int) -> bool:
        if not self.cfg.sessions:
            return True
        return self._in_hours(self.cfg.sessions, self._local(t)[0])

    def _asia_update(self, c: Candle, i: int) -> None:
        if not self.cfg.asia_sess:
            return
        inside = self._in_hours(self.cfg.asia_sess, self._local(c.t)[0])
        if inside and not self._asia_in:
            self.asia_h, self.asia_l = c.h, c.l
        elif inside:
            self.asia_h, self.asia_l = max(self.asia_h, c.h), min(self.asia_l, c.l)
        if not inside and self._asia_in:  # session just ended -> freeze the range
            self.asia_hf, self.asia_lf = self.asia_h, self.asia_l
            self.asia_hs = self.asia_ls = False
            self.asia_hs_idx = self.asia_ls_idx = None
        if not inside:
            if self.asia_hf is not None and not self.asia_hs and c.h > self.asia_hf:
                self.asia_hs, self.asia_hs_idx = True, i
            if self.asia_lf is not None and not self.asia_ls and c.l < self.asia_lf:
                self.asia_ls, self.asia_ls_idx = True, i
        self._asia_in = inside

    def _ob_update(self, i: int) -> None:
        if not self.cfg.use_ob or i - self.base < 8:
            return
        c = self.at(i)
        for z in self.obs:  # mitigation first, then new blocks (same order as the Pine script)
            if z.state == "ob" and ((z.kind == "bull" and c.c < z.bottom) or (z.kind == "bear" and c.c > z.top)):
                z.state = "dead"
        atr = self.atr(i)
        if atr <= 0:
            return
        body = abs(c.c - c.o)
        hi5 = max(self.at(j).h for j in range(i - 5, i))
        lo5 = min(self.at(j).l for j in range(i - 5, i))
        for kind, cond, opp in (("bull", c.c > c.o and c.c > hi5, lambda x: x.c < x.o),
                                ("bear", c.c < c.o and c.c < lo5, lambda x: x.c > x.o)):
            if cond and body >= self.cfg.ob_disp_atr * atr:
                for j in range(i - 1, max(self.base, i - 20) - 1, -1):
                    if opp(self.at(j)):
                        x = self.at(j)
                        self.obs.append(Zone(-1, kind, x.h, x.l, x.t, j, "ob", kind))
                        break
        self.obs = [z for z in self.obs if z.state == "ob"][-12:]

    def _rec(self, d: str, i: int, entry: float, c: Candle):
        """Research mode: both target variants + the context needed to apply gates after the fact."""
        tl, _ = self._target(d, i, entry)
        tp, kp = self._target_pools(d, i, entry)
        if tl is None and tp is None:
            return None
        target, kind = (tp, kp) if tp is not None else (tl, "swing")
        h, wd, _k = self._local(c.t)
        return target, kind, {"t_ltf": tl, "t_pools": tp, "hour": h, "wd": wd, "dkey": self._dkey(c.t),
                              "b_struct": self.bias("struct"), "b_ema": self.bias("ema"), "b_dol": self.bias("dol")}

    def _gate(self, d: str, c: Candle) -> bool:
        cfg = self.cfg
        if cfg.record:
            return True
        if not self._in_session(c.t):
            return False
        if cfg.no_weekend and self._local(c.t)[1] >= 5:
            return False
        if cfg.max_trades_day and self._day_count.get(self._dkey(c.t), 0) >= cfg.max_trades_day:
            return False
        b = self.bias()
        return b == "any" or b == d

    def _apply_budget(self, c: Candle, sigs: list[Signal]) -> list[Signal]:
        """Count emitted signals per UTC day; if two fire on the same candle, keep only what fits."""
        if not sigs:
            return sigs
        day = self._dkey(c.t)
        cap = self.cfg.max_trades_day
        keep = sigs if not cap else sigs[:max(0, cap - self._day_count.get(day, 0))]
        for s in sigs[len(keep):]:
            if s in self.signals:
                self.signals.remove(s)
        self._day_count[day] = self._day_count.get(day, 0) + len(keep)
        return keep

    def _ladder(self, d: str, entry: float, risk: float, tp1: float) -> tuple[float, float]:
        if self.cfg.exit_mode != "ladder":
            return 0.0, 0.0
        if d == "long":
            tp2 = max(entry + self.cfg.tp2_r * risk, tp1)
            return tp2, max(entry + self.cfg.tp3_r * risk, tp2)
        tp2 = min(entry - self.cfg.tp2_r * risk, tp1)
        return tp2, min(entry - self.cfg.tp3_r * risk, tp2)

    def _target_pools(self, d: str, i: int, entry: float) -> tuple[Optional[float], str]:
        """Nearest unswept liquidity of ANY pool: LTF swings, PDH/PDL, HTF pivots, Asia range."""
        long = d == "long"
        cands: list[tuple[float, str]] = []
        t, k = self._target(d, i, entry)
        if t is not None:
            cands.append((t, k))
        if self.cfg.htf_pools:
            hi, lo = self._htf_pivots()
            for p, px in (hi if long else lo):
                later = self.htf[p + 1:] + ([self._hcur] if self._hcur else [])
                if long and px > entry and all(x.h < px for x in later):
                    cands.append((px, "htf-swing"))
                if not long and px < entry and all(x.l > px for x in later):
                    cands.append((px, "htf-swing"))
        if self.cfg.asia_sess:
            if long and self.asia_hf is not None and not self.asia_hs and self.asia_hf > entry:
                cands.append((self.asia_hf, "Asia"))
            if not long and self.asia_lf is not None and not self.asia_ls and self.asia_lf < entry:
                cands.append((self.asia_lf, "Asia"))
        if not cands:
            return None, ""
        return min(cands, key=lambda x: abs(x[0] - entry))

    def _htf_grab(self, d: str, ext: float, s: int) -> bool:
        """Did the run starting at index s take an HTF pivot that was still unswept when the run began?"""
        long = d == "long"
        sec, k = TF_SECONDS[self.cfg.htf_tf], self.cfg.htf_pivot_k
        t_s = self.at(s).t
        hi, lo = self._htf_pivots()
        for p, px in (lo if long else hi):
            if self.htf[p + k].t + sec > t_s:  # pivot not confirmed yet when the run began
                continue
            if (long and ext >= px) or (not long and ext <= px):
                continue
            t_p = self.htf[p].t
            before = [self.at(j) for j in range(self.base, s) if self.at(j).t >= t_p]
            if all((x.l >= px) if long else (x.h <= px) for x in before):
                return True
        return False

    def _target_htf(self, d: str, entry: float, risk: float, i: int) -> tuple[Optional[float], str]:
        """Nearest unswept HTF swing / PDH-PDL that gives RR >= MIN_RR (not just the nearest level)."""
        long = d == "long"
        cands: list[tuple[float, str]] = []
        hi, lo = self._htf_pivots()
        for p, px in (hi if long else lo):
            later = [x for x in self.htf[p + 1:]] + ([self._hcur] if self._hcur else [])
            if long and px > entry and all(x.h < px for x in later):
                cands.append((px, "htf-swing"))
            if not long and px < entry and all(x.l > px for x in later):
                cands.append((px, "htf-swing"))
        lv = self.levels()
        day = self.at(i).t // 86400
        today = [x for x in self.candles if x.t // 86400 == day]
        if long and lv["pdh"] and lv["pdh"] > entry and max(x.h for x in today) < lv["pdh"]:
            cands.append((lv["pdh"], "PDH"))
        if not long and lv["pdl"] and lv["pdl"] < entry and min(x.l for x in today) > lv["pdl"]:
            cands.append((lv["pdl"], "PDL"))
        ok = [(px, k) for px, k in cands if abs(px - entry) / risk >= self.cfg.min_rr]
        if not ok:
            return None, ""
        px, k = min(ok, key=lambda x: abs(x[0] - entry))
        return px, k

    # ---------------------------------------------------------------- FVG detect
    def _detect_fvg(self, i: int) -> None:
        c1, c3 = self.at(i - 2), self.at(i)
        atr = self.atr(i)
        if atr <= 0:
            return
        min_h = self.cfg.min_fvg_atr * atr
        z = None
        if c3.l > c1.h and (c3.l - c1.h) >= min_h:
            z = Zone(self._zid, "bull", top=c3.l, bottom=c1.h, t_start=c1.t, idx_formed=i)
        elif c3.h < c1.l and (c1.l - c3.h) >= min_h:
            z = Zone(self._zid, "bear", top=c1.l, bottom=c3.h, t_start=c1.t, idx_formed=i)
        if z:
            self._zid += 1
            self.zones.append(z)
            alive = [x for x in self.zones if x.state in ("fvg", "ifvg")]
            for old in alive[:-60]:  # cap number of live zones
                old.state, old.t_end = "dead", c3.t

    # --------------------------------------------------------------- zone update
    def _update_zones(self, i: int) -> list[Signal]:
        c = self.at(i)
        out: list[Signal] = []
        for z in self.zones:
            if z.state not in ("fvg", "ifvg"):
                continue
            if i - z.idx_formed > self.cfg.zone_max_age:
                z.state, z.t_end = "dead", c.t
                continue
            if z.state == "fvg":
                if z.kind == "bear" and c.c > z.top:
                    self._invert(z, i, c, "long")
                elif z.kind == "bull" and c.c < z.bottom:
                    self._invert(z, i, c, "short")
                continue
            # state == ifvg
            if i <= z.idx_inverted:
                continue
            if i - z.idx_inverted > self.cfg.retest_window:
                z.state, z.t_end = "dead", c.t
                continue
            if (z.direction == "long" and c.c < z.bottom) or (z.direction == "short" and c.c > z.top):
                z.state, z.t_end = "dead", c.t  # zone failed
                continue
            if "ifvg" in self.cfg.strategies and self._is_retest(z, c):
                # overlapping zones can all be retested by the same candle: one signal per
                # direction per candle is enough
                if any(s.direction == z.direction for s in out):
                    continue
                sig = self._evaluate(z, i, c)
                if sig:
                    z.state, z.t_end = "done", c.t
                    self.signals.append(sig)
                    out.append(sig)
        return out

    @staticmethod
    def _invert(z: Zone, i: int, c: Candle, direction: str) -> None:
        z.state, z.direction, z.idx_inverted, z.t_inverted = "ifvg", direction, i, c.t

    @staticmethod
    def _is_retest(z: Zone, c: Candle) -> bool:
        mid = (z.top + z.bottom) / 2
        if z.direction == "long":
            return c.l <= z.top and c.c > c.o and c.c >= mid
        return c.h >= z.bottom and c.c < c.o and c.c <= mid

    # ---------------------------------------------------------------- evaluation
    def _swept(self, direction: str, lo: int, hi: int) -> bool:
        """Was a swing low (long) / swing high (short) swept and reclaimed within [lo, hi]?"""
        k = self.cfg.pivot_k
        lo = max(lo, self.base + k + 1)
        for s in range(lo, hi + 1):
            cs = self.at(s)
            for p in range(max(self.base + k, s - 60), s - k):
                if direction == "long":
                    if self._pivot_low(p) and cs.l < self.at(p).l < cs.c:
                        return True
                else:
                    if self._pivot_high(p) and cs.h > self.at(p).h > cs.c:
                        return True
        return False

    def _order_flow(self, direction: str, i: int) -> dict:
        c = self.at(i)
        long = direction == "long"
        ratio = c.delta / c.v if c.v > 0 else 0.0
        delta_ok = ratio >= self.cfg.delta_min if long else ratio <= -self.cfg.delta_min

        cvd_div = False
        lo = max(self.base, i - 10)
        if i - lo >= 3:
            window = range(lo, i)
            if long:
                j = min(window, key=lambda x: self.at(x).l)
                cvd_div = c.l <= self.at(j).l and c.cvd > self.at(j).cvd
            else:
                j = max(window, key=lambda x: self.at(x).h)
                cvd_div = c.h >= self.at(j).h and c.cvd < self.at(j).cvd

        absorption = False
        vols = [self.at(x).v for x in range(max(self.base, i - 20), i)]
        if vols:
            avg = sum(vols) / len(vols)
            atr = self.atr(i)
            mid = (c.h + c.l) / 2
            in_dir = c.c > mid if long else c.c < mid
            absorption = avg > 0 and c.v >= self.cfg.abs_vol_mult * avg and (c.h - c.l) <= 1.5 * atr and in_dir
        return {"delta": delta_ok, "cvd_div": cvd_div, "absorption": absorption,
                "delta_ratio": round(ratio, 3)}

    def _target(self, direction: str, i: int, entry: float) -> tuple[Optional[float], str]:
        long = direction == "long"
        best, kind = None, ""
        lo = max(self.base + self.cfg.pivot_k, i - 300)
        for p in range(lo, i - self.cfg.pivot_k + 1):
            if long and self._pivot_high(p):
                px = self.at(p).h
                if px > entry and max(self.at(j).h for j in range(p + 1, i + 1)) < px:
                    if best is None or px < best:
                        best, kind = px, "swing"
            elif not long and self._pivot_low(p):
                px = self.at(p).l
                if px < entry and min(self.at(j).l for j in range(p + 1, i + 1)) > px:
                    if best is None or px > best:
                        best, kind = px, "swing"
        lv = self.levels()
        today = [x for x in self.candles if x.t // 86400 == self.at(i).t // 86400]
        if long and lv["pdh"] and lv["pdh"] > entry and (not today or max(x.h for x in today) < lv["pdh"]):
            if best is None or lv["pdh"] < best:
                best, kind = lv["pdh"], "PDH"
        if not long and lv["pdl"] and lv["pdl"] < entry and (not today or min(x.l for x in today) > lv["pdl"]):
            if best is None or lv["pdl"] > best:
                best, kind = lv["pdl"], "PDL"
        return best, kind

    def _evaluate(self, z: Zone, i: int, c: Candle) -> Optional[Signal]:
        d = z.direction
        atr = self.atr(i)
        if atr <= 0:
            return None
        swept = self._swept(d, z.idx_formed - self.cfg.sweep_lookback, z.idx_inverted)
        if self.cfg.require_sweep and not swept:
            return None
        flags = self._order_flow(d, i)
        n = sum(bool(flags[k]) for k in ("delta", "cvd_div", "absorption"))
        if n < self.cfg.of_min:
            return None
        flags["sweep"] = swept

        if not self._gate(d, c):
            return None
        entry = c.c
        buf = self.cfg.stop_buffer_atr * atr
        stop = (min(z.bottom, c.l) - buf) if d == "long" else (max(z.top, c.h) + buf)
        risk = abs(entry - stop)
        if risk <= 0:
            return None
        if self.cfg.target_mode == "htf":
            target, kind = self._target_htf(d, entry, risk, i)
        elif self.cfg.target_mode == "pools":
            target, kind = self._target_pools(d, i, entry)
        else:
            target, kind = self._target(d, i, entry)
        if self.cfg.record:
            rec = self._rec(d, i, entry, c)
            if rec is None:
                return None
            target, kind = rec[0], rec[1]
            flags.update(rec[2])
        if target is None or risk <= 0:
            return None
        if self.cfg.min_risk_pct and risk / entry * 100 < self.cfg.min_risk_pct:
            return None
        rr = abs(target - entry) / risk
        if rr < self.cfg.min_rr:
            return None
        tp2, tp3 = self._ladder(d, entry, risk, target)
        sig = Signal(self._sid, z.id, d, c.t, entry, stop, target, round(rr, 2),
                     z.top, z.bottom, flags, kind, tp2=tp2, tp3=tp3)
        self._sid += 1
        return sig

    # ------------------------------------------------------------------ CISD
    def _cisd(self, i: int) -> list[Signal]:
        if i - self.base < self.cfg.cisd_lookback + 3:
            return []
        out = []
        for d in ("long", "short"):
            sig = self._cisd_check(d, i)
            if sig:
                out.append(sig)
        return out

    def _liquidity(self, d: str, ext: float, s: int, atr: float) -> dict:
        """POI of a CISD: what did the run's extreme `ext` (run starting at index s) grab or tap?"""
        cfg, long = self.cfg, d == "long"
        k = cfg.pivot_k
        tol = cfg.cisd_tap_atr * atr
        swing = tap = False
        for p in range(max(self.base + k, s - cfg.cisd_pool_lookback), s - k):
            if long and self._pivot_low(p):
                lvl = self.at(p).l
                if ext < lvl and all(self.at(j).l >= lvl for j in range(p + 1, s)):
                    swing = True  # grab: a still-unswept swing low was taken
                    break
                tap = tap or ext <= lvl + tol  # tap: ended right at the swing low
            elif not long and self._pivot_high(p):
                lvl = self.at(p).h
                if ext > lvl and all(self.at(j).h <= lvl for j in range(p + 1, s)):
                    swing = True
                    break
                tap = tap or ext >= lvl - tol
        lv = self.levels()
        pd = bool(lv["pdl"] and ext < lv["pdl"]) if long else bool(lv["pdh"] and ext > lv["pdh"])
        fvg = False
        for z in self.zones:
            if z.state != "fvg" or z.idx_formed >= s:
                continue
            tol = 0.25 * (z.top - z.bottom)
            if long and z.kind == "bull" and z.bottom - tol <= ext <= z.top:
                fvg = True
            if not long and z.kind == "bear" and z.bottom <= ext <= z.top + tol:
                fvg = True
        out = {"swept_swing": swing, "at_swing": tap and not swing, "swept_pd": pd, "in_fvg": fvg}
        if cfg.htf_pools:
            out["swept_htf"] = self._htf_grab(d, ext, s)
        if cfg.asia_sess:
            idx = self.asia_ls_idx if long else self.asia_hs_idx
            out["swept_asia"] = idx is not None and idx >= s
        if cfg.use_ob:
            ob = False
            for z in self.obs:
                if z.state != "ob" or z.idx_formed >= s:
                    continue
                tl = 0.25 * (z.top - z.bottom)
                if long and z.kind == "bull" and z.bottom - tl <= ext <= z.top:
                    ob = True
                if not long and z.kind == "bear" and z.bottom <= ext <= z.top + tl:
                    ob = True
            out["in_ob"] = ob
        return out

    def _cisd_check(self, d: str, i: int) -> Optional[Signal]:
        cfg = self.cfg
        c = self.at(i)
        long = d == "long"

        def old_delivery(x: Candle) -> bool:  # the delivery that is being changed
            return x.c < x.o if long else x.c > x.o

        e = next((j for j in range(i - 1, max(self.base, i - cfg.cisd_max_back) - 1, -1)
                  if old_delivery(self.at(j))), None)
        if e is None:
            return None
        s = e
        while s - 1 >= self.base and old_delivery(self.at(s - 1)):
            s -= 1
        level = self.at(s).o

        # first body close through the level
        if not ((c.c > level) if long else (c.c < level)):
            return None
        if any(((self.at(j).c > level) if long else (self.at(j).c < level)) for j in range(e + 1, i)):
            return None  # already triggered by an earlier candle

        # the run must have made a new extreme versus the lookback window
        lo = max(self.base, s - cfg.cisd_lookback)
        if long:
            ext = min(self.at(j).l for j in range(s, i + 1))
            new_ext = not (lo < s and ext > min(self.at(j).l for j in range(lo, s)))
        else:
            ext = max(self.at(j).h for j in range(s, i + 1))
            new_ext = not (lo < s and ext < max(self.at(j).h for j in range(lo, s)))

        atr = self.atr(i)
        if atr <= 0:
            return None
        liq = self._liquidity(d, ext, s, atr)
        n_liq = sum(liq.values())
        if n_liq < cfg.cisd_min_liq:
            return None
        if not new_ext and not (liq["at_swing"] or liq["in_fvg"]):
            return None  # no new extreme and no POI tap

        # V-shape recovery + displacement
        idx_ext = (min(range(s, i + 1), key=lambda j: self.at(j).l) if long
                   else max(range(s, i + 1), key=lambda j: self.at(j).h))
        bars = i - idx_ext
        leg = (c.c - ext) if long else (ext - c.c)
        big_body = any(
            abs(self.at(j).c - self.at(j).o) >= cfg.cisd_body_atr * atr
            and ((self.at(j).c > self.at(j).o) if long else (self.at(j).c < self.at(j).o))
            for j in range(idx_ext, i + 1))
        new_fvg = any(z.kind == ("bull" if long else "bear") and z.idx_formed > idx_ext for z in self.zones)
        disp = big_body or new_fvg
        v_shape = bars <= cfg.cisd_v_max and leg >= cfg.cisd_v_leg_atr * atr
        if cfg.cisd_require_disp and not (disp and v_shape):
            return None

        of = self._order_flow(d, i)
        if sum(bool(of[k]) for k in ("delta", "cvd_div", "absorption")) < cfg.cisd_of_min:
            return None
        if not self._gate(d, c):
            return None

        entry = c.c
        buf = cfg.stop_buffer_atr * atr
        stop = ext - buf if long else ext + buf
        risk = abs(entry - stop)
        if risk <= 0 or (cfg.min_risk_pct and risk / entry * 100 < cfg.min_risk_pct):
            return None
        if cfg.target_mode == "htf":
            target, kind = self._target_htf(d, entry, risk, i)
        elif cfg.target_mode == "pools":
            target, kind = self._target_pools(d, i, entry)
        else:
            target, kind = self._target(d, i, entry)
        xtra: dict = {}
        if cfg.record:
            rec = self._rec(d, i, entry, c)
            if rec is None:
                return None
            target, kind, xtra = rec
        if target is None:
            return None
        rr = abs(target - entry) / risk
        if rr < cfg.min_rr:
            return None
        tp2, tp3 = self._ladder(d, entry, risk, target)

        sig = Signal(self._sid, -1, d, c.t, entry, stop, target, round(rr, 2),
                     level if long else ext, ext if long else level,
                     {**of, **liq, **xtra, "n_liq": n_liq, "disp": disp, "v_shape": v_shape,
                      "v_leg_atr": round(leg / atr, 2), "v_bars": bars},
                     kind, kind="cisd", level=level, t_start=self.at(s).t, tp2=tp2, tp3=tp3)
        self._sid += 1
        self.signals.append(sig)
        return sig
