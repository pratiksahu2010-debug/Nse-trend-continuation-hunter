from __future__ import annotations

import asyncio
import logging
import math
from datetime import date, datetime, time, timedelta, timezone
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx

from app.upstox_feed import Candle

logger = logging.getLogger(__name__)
HISTORY_URL = "https://api.upstox.com/v3/historical-candle"
RETRYABLE_STATUS = {429, 500, 502, 503, 504}

def _retry_delay(response: httpx.Response, attempt: int) -> float:
    raw = response.headers.get("Retry-After", "")
    try:
        delay = float(raw)
    except (TypeError, ValueError):
        delay = float(2 ** attempt)
    return max(0.0, min(delay, 10.0))


def parse_historical_candles(payload: dict, instrument_key: str, now: datetime | None = None) -> list[Candle]:
    """Parse Upstox V3 [ts, O, H, L, C, volume, OI] rows; keep completed 5m bars only."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    rows = payload.get("data", {}).get("candles", [])
    if not isinstance(rows, list):
        raise ValueError("Historical response data.candles must be a list")
    parsed: dict[datetime, Candle] = {}
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) < 6:
            continue
        try:
            start = datetime.fromisoformat(str(row[0]).replace("Z", "+00:00"))
            if start.tzinfo is None:
                continue
            start = start.astimezone(timezone.utc)
            o, h, low, close = [float(row[i]) for i in range(1, 5)]
            raw_volume = float(row[5])
            if not math.isfinite(raw_volume) or not raw_volume.is_integer():
                continue
            volume = int(raw_volume)
        except (TypeError, ValueError, OverflowError):
            continue
        if start + timedelta(minutes=5) > now:
            continue
        local = start.astimezone(ZoneInfo("Asia/Kolkata"))
        if (start.second or start.microsecond or start.minute % 5
                or local.weekday() >= 5
                or not (time(9, 15) <= local.time() <= time(15, 25))):
            continue
        if (not all(math.isfinite(v) for v in (o, h, low, close))
                or min(o, h, low, close) <= 0 or volume < 0
                or h < max(o, close, low) or low > min(o, close, h)):
            continue
        parsed[start] = Candle(instrument_key, start, o, h, low, close, volume)
    return [parsed[k] for k in sorted(parsed)]


async def fetch_history_for_instrument(
    client: httpx.AsyncClient,
    access_token: str,
    instrument_key: str,
    from_date: date,
    to_date: date,
) -> list[Candle]:
    key = quote(instrument_key, safe="")
    url = f"{HISTORY_URL}/{key}/minutes/5/{to_date.isoformat()}/{from_date.isoformat()}"
    headers = {"Authorization": f"Bearer {access_token}", "Accept": "application/json"}
    response = None
    for attempt in range(3):
        try:
            response = await client.get(url, headers=headers)
        except httpx.TransportError:
            if attempt == 2:
                raise
            await asyncio.sleep(float(2 ** attempt))
            continue
        if response.status_code in RETRYABLE_STATUS and attempt < 2:
            await asyncio.sleep(_retry_delay(response, attempt))
            continue
        response.raise_for_status()
        break
    if response is None:
        raise RuntimeError("Historical API request failed without a response")
    payload = response.json()
    if payload.get("status") != "success":
        raise RuntimeError(f"Upstox historical API returned status={payload.get('status')!r}")
    return parse_historical_candles(payload, instrument_key)


async def warmup_history(
    access_token: str,
    instrument_keys: list[str],
    persist,
    lookback_days: int = 10,
    concurrency: int = 5,
    persist_many=None,
) -> dict[str, int]:
    """Fetch 5m history with bounded concurrency; persist only complete bars."""
    if not access_token:
        raise ValueError("UPSTOX_ACCESS_TOKEN is required for historical warm-up")
    if not 1 <= lookback_days <= 30:
        raise ValueError("Minute history lookback must be between 1 and 30 calendar days")
    today = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    from_date = today - timedelta(days=lookback_days)
    workers = max(1, min(concurrency, 10))
    semaphore = asyncio.Semaphore(workers)
    counts: dict[str, int] = {}
    limits = httpx.Limits(max_connections=workers, max_keepalive_connections=workers)
    timeout = httpx.Timeout(20.0, connect=8.0)
    async with httpx.AsyncClient(timeout=timeout, limits=limits, follow_redirects=True) as client:
        async def one(key: str):
            async with semaphore:
                candles = await fetch_history_for_instrument(client, access_token, key, from_date, today)
                if persist_many is not None:
                    await persist_many(candles)
                else:
                    for candle in candles:
                        await persist(candle)
                counts[key] = len(candles)
                logger.info("Historical warm-up %s: %d completed 5m candles", key, len(candles))

        results = await asyncio.gather(*(one(k) for k in instrument_keys), return_exceptions=True)
    for key, result in zip(instrument_keys, results):
        if isinstance(result, Exception):
            counts[key] = 0
            logger.error("Historical warm-up failed for %s: %s", key, result)
    return counts
