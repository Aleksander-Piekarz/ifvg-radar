import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager
from collections import deque

from fastapi import FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .candles import CandleBuilder
from .config import Config
from .detector import Engine
from .feeds import make_feed
from .notify import notify
from .scalp import ScalpFilter
from . import journal, replay, trials

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("app")

HERE = os.path.dirname(__file__)


class State:
    def __init__(self) -> None:
        self.cfg = Config()
        self.engine = Engine(self.cfg)
        self.scalp = ScalpFilter(self.cfg) if self.cfg.gold_scalping else None
        self.accepted = deque(maxlen=500)
        self.builder = CandleBuilder(self.cfg.tf_sec)
        self.feed = make_feed(self.cfg)
        self.clients: set[WebSocket] = set()
        self.ready = False

    # ---- serialisation
    def signals(self):
        if self.scalp is None:
            return self.engine.signals
        first = self.engine.candles[0].t if self.engine.candles else 0
        return [s for s in self.accepted if s.t >= first]

    def process_closed(self, candle):
        candidates = self.engine.add_closed(candle)
        if self.scalp is None:
            return candidates
        signals = self.scalp.update(candle, candidates)
        self.accepted.extend(signals)
        return signals

    def forming_json(self):
        c = self.builder.cur
        if c is None:
            return None
        last_cvd = self.engine.candles[-1].cvd if self.engine.candles else 0.0
        j = c.to_json()
        j["cvd"] = round(last_cvd + c.delta, 4)
        j["vwap"] = round(self.engine.vwap_preview(c), 2)
        return j

    def overlay_json(self) -> dict:
        e = self.engine
        return {
            "zones": [z.to_json() for z in e.zones if z.state != "dead"],
            "signals": [s.to_json() for s in self.signals()[-100:]],
            "scalp": self.scalp.summary() if self.scalp else None,
            "levels": e.levels(),
        }

    def full_state(self) -> dict:
        return {
            "config": {"symbol": self.cfg.symbol, "timeframe": self.cfg.timeframe,
                       "market": self.cfg.market, "feed": self.cfg.feed, "tf_sec": self.cfg.tf_sec,
                       "scalp_min_samples": self.cfg.scalp_min_samples, "scalp_cost": self.cfg.scalp_cost},
            "candles": [c.to_json() for c in self.engine.candles],
            "forming": self.forming_json(),
            **self.overlay_json(),
        }

    async def broadcast(self, msg: dict) -> None:
        if not self.clients:
            return
        data = json.dumps(msg)
        dead = []
        for ws in list(self.clients):
            try:
                await ws.send_text(data)
            except Exception:  # noqa: BLE001
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)

    # ---- pipeline
    async def bootstrap(self) -> None:
        closed, forming = await self.feed.history()
        for c in closed:
            self.process_closed(c)
        self.builder.seed(forming)
        log.info("bootstrapped %d candles, %d zones, %d historic signals",
                 len(closed), len(self.engine.zones), len(self.engine.signals))

    async def _on_close(self, closed, live: bool) -> None:
        sigs = self.process_closed(closed)
        for s in sigs:
            log.info("SIGNAL %s", s.to_json())
            if live:
                asyncio.create_task(notify(self.cfg, s))
        await self.broadcast({"type": "close", "candle": closed.to_json(),
                              "forming": self.forming_json(), **self.overlay_json()})

    async def run_feed(self) -> None:
        while True:
            try:
                await self.bootstrap()
                break
            except Exception as e:  # noqa: BLE001
                log.error("bootstrap failed: %r - retry in 5s", e)
                await asyncio.sleep(5)
        self.ready = True
        await self.broadcast({"type": "snapshot", **self.full_state()})
        async for t in self.feed.trades():
            if t is None:  # reconnected: repair the gap from REST history
                try:
                    closed, forming = await self.feed.history()
                    for c in closed:
                        if not self.engine.candles or c.t > self.engine.candles[-1].t:
                            self.process_closed(c)
                    self.builder.seed(forming)
                    await self.broadcast({"type": "snapshot", **self.full_state()})
                except Exception as e:  # noqa: BLE001
                    log.warning("resync failed: %r", e)
                continue
            closed = self.builder.on_trade(*t)
            if closed is not None:
                await self._on_close(closed, live=True)

    async def run_ticks(self) -> None:
        last = -1
        while True:
            await asyncio.sleep(0.4)
            if self.builder.version != last and self.clients:
                last = self.builder.version
                f = self.forming_json()
                if f:
                    await self.broadcast({"type": "tick", "candle": f})


state = State()


@asynccontextmanager
async def lifespan(app: FastAPI):
    tasks = [asyncio.create_task(state.run_feed()), asyncio.create_task(state.run_ticks())]
    yield
    for t in tasks:
        t.cancel()


app = FastAPI(title="IFVG Radar", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=os.path.join(HERE, "static")), name="static")


@app.get("/")
async def index():
    return FileResponse(os.path.join(HERE, "static", "index.html"))


@app.get("/api/health")
async def health():
    return {"ready": state.ready, "candles": len(state.engine.candles), "clients": len(state.clients)}


@app.get("/api/signals")
async def api_signals(since: int = 0, kind: str = "", limit: int = 100,
                      x_api_key: str = Header(default="")):
    """Pull API for scripts / n8n / bridges. Set API_KEY to require header X-API-Key."""
    if state.cfg.api_key and x_api_key != state.cfg.api_key:
        raise HTTPException(status_code=401, detail="bad api key")
    sigs = [s.to_json() for s in state.signals() if s.t > since and (not kind or s.kind == kind)]
    return {"symbol": state.cfg.symbol, "timeframe": state.cfg.timeframe, "signals": sigs[-max(1, min(limit, 500)):]}


@app.get("/learn")
async def learn_page():
    return FileResponse(os.path.join(HERE, "static", "learn.html"))


@app.get("/api/replay")
async def api_replay(symbol: str = "", tf: str = "", market: str = "", start: str = "", end: str = "",
                     kinds: str = "ifvg,cisd", profile: str = "study"):
    """History replay for the learning page: candles + every candidate setup with context and outcome."""
    d0, d1 = replay.default_range()
    try:
        start_d = replay.parse_date(start) if start else d0
        end_d = replay.parse_date(end) if end else d1
        cache = os.path.join(os.environ.get("DATA_DIR", "./data"), "cache")
        return await asyncio.to_thread(
            replay.build, (symbol or state.cfg.symbol).upper(), market or state.cfg.market,
            tf or state.cfg.timeframe, start_d, end_d, cache, kinds, profile)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:  # noqa: BLE001  (network / data errors)
        log.warning("replay failed: %r", e)
        raise HTTPException(status_code=502, detail=f"data error: {e!r}")


class JournalIn(BaseModel):
    """One answer of the learner, sent BEFORE the radar's plan and the outcome are shown."""
    symbol: str = Field(max_length=24)
    tf: str = Field(max_length=8)
    profile: str = Field(max_length=12)
    t: int
    kind: str = Field(max_length=8)
    direction: str  # the radar's direction (hidden from the learner until the answer is saved)
    decision: str
    structure: str
    auto_structure: str | None = None
    confidence: int = 2
    note: str = Field(default="", max_length=journal.MAX_NOTE)
    grade: str = Field(default="", max_length=4)
    rr: float | None = None
    outcome_r: float | None = None
    flags: list[str] = Field(default_factory=list, max_length=20)


@app.post("/api/journal")
async def journal_add(body: JournalIn):
    try:
        entry = await asyncio.to_thread(journal.add, body.model_dump())
    except journal.Duplicate:
        raise HTTPException(status_code=409, detail="Ten setup jest już ocenione (druga odpowiedź mierzyłaby pamięć).")
    except (ValueError, TypeError) as e:
        raise HTTPException(status_code=400, detail=str(e))
    entries = await asyncio.to_thread(journal.load)
    return {"entry": entry, "stats": journal.stats(entries)}


@app.get("/api/journal")
async def journal_get(limit: int = 50):
    entries = await asyncio.to_thread(journal.load)
    return {"stats": journal.stats(entries), "keys": [e.get("key") for e in entries],
            "entries": entries[-max(1, min(limit, 500)):][::-1], "trials": trials.summary()}


@app.get("/api/journal.csv")
async def journal_csv():
    entries = await asyncio.to_thread(journal.load)
    return Response(journal.to_csv(entries), media_type="text/csv",
                    headers={"Content-Disposition": "attachment; filename=journal.csv"})


@app.get("/api/trials")
async def trials_get():
    return trials.summary()


@app.get("/api/state")
async def get_state():
    return state.full_state()


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    try:
        await ws.send_json({"type": "snapshot", **state.full_state()})
        state.clients.add(ws)
        while True:
            await ws.receive_text()  # keep-alive; client sends nothing important
    except WebSocketDisconnect:
        pass
    finally:
        state.clients.discard(ws)
