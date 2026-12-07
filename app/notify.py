import hashlib
import hmac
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
    keys = ("swept_swing", "at_swing", "swept_pd", "in_fvg", "disp", "v_shape",
            "delta", "cvd_div", "absorption") if s.kind == "cisd" else ("sweep", "delta", "cvd_div", "absorption")
    on = [k for k in keys if f.get(k)]
    if s.kind == "cisd":
        head = f"{arrow} {cfg.symbol} {cfg.timeframe} - CISD\nPoziom CISD: {s.level:,.1f}\n"
    else:
        head = f"{arrow} {cfg.symbol} {cfg.timeframe} - IFVG retest\nStrefa: {s.zone_bottom:,.1f} - {s.zone_top:,.1f}\n"
    return (
        head +
        f"Wejscie: {s.entry:,.1f}\nSL: {s.stop:,.1f}\nTP: {s.target:,.1f} ({s.target_kind})\n"
        f"RR: {s.rr}\nPotwierdzenia: {', '.join(on) or '-'}"
    )


async def send_webhook(cfg: Config, s: Signal) -> None:
    """POST the signal as JSON; body signed with HMAC-SHA256 (hex) in X-Signature when a secret is set.
    The radar only reports - it never places orders. A receiver (n8n, script, EA bridge) decides what to do."""
    body = json.dumps({"symbol": cfg.symbol, "timeframe": cfg.timeframe, "signal": s.to_json()},
                      separators=(",", ":")).encode()
    headers = {"Content-Type": "application/json"}
    if cfg.webhook_secret:
        headers["X-Signature"] = hmac.new(cfg.webhook_secret.encode(), body, hashlib.sha256).hexdigest()
    try:
        async with httpx.AsyncClient(timeout=10) as cli:
            await cli.post(cfg.webhook_url, content=body, headers=headers)
    except Exception as e:  # noqa: BLE001
        log.warning("webhook failed: %r", e)


async def notify(cfg: Config, s: Signal) -> None:
    os.makedirs(cfg.data_dir, exist_ok=True)
    with open(os.path.join(cfg.data_dir, "signals.jsonl"), "a") as fh:
        fh.write(json.dumps(s.to_json()) + "\n")
    if cfg.webhook_url:
        await send_webhook(cfg, s)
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
