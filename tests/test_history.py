from datetime import datetime, timezone
from app.history import parse_historical_candles


def test_history_parser_filters_incomplete_and_invalid_candles():
    now = datetime(2026, 12, 17, 4, 20, tzinfo=timezone.utc)
    payload = {"data":{"candles":[
        ["2026-12-17T09:45:00+05:30",100,102,99,101,500,0],
        ["2026-12-17T09:50:00+05:30",101,103,100,102,600,0],
        ["2026-12-17T09:55:00+05:30",102,100,103,101,700,0],
        ["bad timestamp",100,101,99,100,100,0],
    ]}}
    candles = parse_historical_candles(payload, "NSE_EQ|TEST", now)
    assert len(candles) == 1
    assert candles[0].start == datetime(2026,12,17,4,15,tzinfo=timezone.utc)
    assert candles[0].volume == 500

import asyncio
import httpx
import pytest

from app.history import fetch_history_for_instrument, _retry_delay


def test_retry_after_is_bounded():
    response = httpx.Response(429, headers={"Retry-After": "999"})
    assert _retry_delay(response, 0) == 10.0
    response = httpx.Response(503, headers={"Retry-After": "invalid"})
    assert _retry_delay(response, 2) == 4.0


@pytest.mark.asyncio
async def test_historical_fetch_retries_rate_limit_then_parses(monkeypatch):
    calls = {"count": 0}
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    def handler(request):
        calls["count"] += 1
        if calls["count"] == 1:
            return httpx.Response(429, headers={"Retry-After": "0"})
        payload = {
            "status": "success",
            "data": {"candles": [[
                "2026-12-16T09:15:00+05:30", 100, 101, 99, 100.5, 500, 0
            ]]}
        }
        return httpx.Response(200, json=payload)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        candles = await fetch_history_for_instrument(
            client, "token", "NSE_EQ|TEST",
            datetime(2026,12,16,tzinfo=timezone.utc).date(),
            datetime(2026,12,17,tzinfo=timezone.utc).date(),
        )
    assert calls["count"] == 2
    assert sleeps == [0.0]
    assert len(candles) == 1
    assert candles[0].close == 100.5


def test_history_parser_rejects_timezone_naive_and_off_session_rows():
    now = datetime(2026, 12, 17, 5, 0, tzinfo=timezone.utc)
    payload = {"data": {"candles": [
        ["2026-12-17T09:15:00", 100, 101, 99, 100, 500, 0],
        ["2026-12-17T15:30:00+05:30", 100, 101, 99, 100, 500, 0],
        ["2026-12-19T09:15:00+05:30", 100, 101, 99, 100, 500, 0],
    ]}}
    assert parse_historical_candles(payload, "NSE_EQ|TEST", now) == []
