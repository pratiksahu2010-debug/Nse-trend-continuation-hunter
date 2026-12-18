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


def _recent_window_is_contiguous(rows, required_bars: int = 90) -> bool:
    """Fail closed on missing/off-session 5m bars within the strategy lookback.

    Overnight and weekend boundaries are allowed; missing bars within a
    regular NSE session are not.
    """
    if len(rows) < required_bars:
        return False
    subset = rows[-required_bars:]
    starts = []
    for row in subset:
        value = row["candle_start"]
        if not isinstance(value, datetime) or value.tzinfo is None:
            return False
        local = value.astimezone(IST)
        if local.weekday() >= 5 or local.minute % 5 or local.second or local.microsecond:
            return False
        if not (time(9, 15) <= local.time() <= time(15, 25)):
            return False
        starts.append(local)

    for previous, current in zip(starts, starts[1:]):
        if previous.date() == current.date() and current - previous != timedelta(minutes=5):
            return False
        if current <= previous:
            return False
    return True


async def process_closed_candle(instrument_key: str, symbol: str, candle) -> int:
    """Evaluate A/B once per fresh, newly persisted, contiguous closed 5m candle."""
    if not _inside_signal_window(candle.start) or not _fresh_closed_candle(candle.start):
        return 0
    rows = await recent_candles(instrument_key, limit=220)
    if len(rows) < 90 or rows[-1]["candle_start"] != candle.start:
        return 0
    if not _recent_window_is_contiguous(rows, required_bars=90):
        logger.warning(
            "Skipping strategy evaluation for %s: recent 90-bar window has an intraday gap or invalid timestamp",
            symbol,
        )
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
            logger.info(
                "Signal persisted id=%s %s %s %s score=%d",
                signal_id, symbol, candidate.module, candidate.direction, candidate.score,
            )
    return created


async def deliver_pending_alerts(on_result=None) -> int:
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
                if on_result:
                    on_result("sent")
            else:
                await mark_alert_failed(item["signal_id"], "Telegram API returned ok=false")
                if on_result:
                    on_result("failed")
        except Exception as exc:
            logger.exception("Telegram delivery failed for signal %s", item["signal_id"])
            await mark_alert_failed(item["signal_id"], exc)
            if on_result:
                on_result("failed")
    return sent


async def alert_retry_loop(on_result=None):
    while True:
        try:
            await deliver_pending_alerts(on_result=on_result)
        except Exception:
            logger.exception("Telegram outbox worker failed; will retry")
        await asyncio.sleep(5)
