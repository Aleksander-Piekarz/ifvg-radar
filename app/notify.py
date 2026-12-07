import json
import logging
import os

import httpx

from .config import Config
from .models import Signal

log = logging.getLogger("notify")


def format_signal(cfg: Config, s: Signal) -> str:
    arrow = "🟢 LONG" if s.direction == "long" else "🔴 SHORT"
    f = s.flags
    on = [k for k in ("sweep", "delta", "cvd_div", "absorption") if f.get(k)]
    return (
        f"{arrow} {cfg.symbol} {cfg.timeframe} - IFVG retest\n"
        f"Strefa: {s.zone_bottom:,.1f} - {s.zone_top:,.1f}\n"
        f"Wejscie: {s.entry:,.1f}\nSL: {s.stop:,.1f}\nTP: {s.target:,.1f} ({s.target_kind})\n"
        f"RR: {s.rr}\nPotwierdzenia: {', '.join(on) or '-'}"
    )


async def notify(cfg: Config, s: Signal) -> None:
    os.makedirs(cfg.data_dir, exist_ok=True)
    with open(os.path.join(cfg.data_dir, "signals.jsonl"), "a") as fh:
        fh.write(json.dumps(s.to_json()) + "\n")
    if not (cfg.telegram_token and cfg.telegram_chat_id):
        return
    try:
        async with httpx.AsyncClient(timeout=10) as cli:
            await cli.post(
                f"https://api.telegram.org/bot{cfg.telegram_token}/sendMessage",
                json={"chat_id": cfg.telegram_chat_id, "text": format_signal(cfg, s)},
            )
    except Exception as e:  # noqa: BLE001
        log.warning("telegram failed: %r", e)
