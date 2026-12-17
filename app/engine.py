from __future__ import annotations

import asyncio
import logging
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd

from app.config import settings
from app.consolidation import evaluate_consolidation
from app.database import insert_signal, mark_alert_failed, mark_alert_sent, pending_alerts, recent_candles
from app.strategy import Candidate, evaluate
from app.telegram import notify

logger = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")


def _inside_signal_window(candle_start) -> bool:
    local_close = candle_start.astimezone(IST) + timedelta(minutes=5)
    return local_close.weekday() < 5 and time(9, 30) <= local_close.time() <= time(15, 0)


def _fresh_closed_candle(candle_start, now=None) -> bool:
    now = now or datetime.now(timezone.utc)
    close_time = candle_start + timedelta(minutes=5)
    age = (now - close_time).total_seconds()
    return -5 <= age <= settings.feed_stale_seconds


async def process_closed_candle(instrument_key: str, symbol: str, candle) -> int:
    """Evaluate A/B once per newly persisted closed 5m candle."""
    if not _inside_signal_window(candle.start) or not _fresh_closed_candle(candle.start):
        return 0
    rows = await recent_candles(instrument_key, limit=220)
    if len(rows) < 90:
        return 0
    frame = pd.DataFrame([dict(row) for row in rows]).rename(columns={"candle_start": "start"})
    candidates: list[Candidate] = []
    if settings.enable_module_a:
        candidates.extend(evaluate(frame, symbol, settings.min_score))
    if settings.enable_module_b:
        candidates.extend(evaluate_consolidation(frame, symbol, settings.min_score))
    created = 0
    for candidate in candidates:
        signal_id = await insert_signal(candidate, instrument_key=instrument_key)
        if signal_id is not None:
            created += 1
            logger.info("Signal persisted id=%s %s %s %s score=%d",
                        signal_id, symbol, candidate.module, candidate.direction, candidate.score)
    return created


async def deliver_pending_alerts() -> int:
    if not (settings.telegram_bot_token and settings.telegram_chat_id):
        return 0
    sent = 0
    for item in await pending_alerts():
        payload = item["payload"]
        payload["candle_time"] = pd.Timestamp(payload["candle_time"]).to_pydatetime()
        candidate = Candidate(**payload)
        try:
            if await notify(candidate, item["signal_id"]):
                await mark_alert_sent(item["signal_id"])
                sent += 1
            else:
                await mark_alert_failed(item["signal_id"], "Telegram API returned ok=false")
        except Exception as exc:
            logger.exception("Telegram delivery failed for signal %s", item["signal_id"])
            await mark_alert_failed(item["signal_id"], exc)
    return sent


async def alert_retry_loop():
    while True:
        try:
            await deliver_pending_alerts()
        except Exception:
            logger.exception("Telegram outbox worker failed; will retry")
        await asyncio.sleep(5)
