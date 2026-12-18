from datetime import datetime, timezone

import pytest

from app.history import warmup_history
from app.upstox_feed import Candle


@pytest.mark.asyncio
async def test_warmup_uses_batch_persistence_when_available(monkeypatch):
    candle_rows = [
        Candle("NSE_EQ|TEST", datetime(2026, 12, 17, 4, 15, tzinfo=timezone.utc),
               100, 102, 99, 101, 500),
        Candle("NSE_EQ|TEST", datetime(2026, 12, 17, 4, 20, tzinfo=timezone.utc),
               101, 103, 100, 102, 600),
    ]

    async def fake_fetch(client, token, key, from_date, to_date):
        return candle_rows

    persisted_one = []
    persisted_batch = []

    async def persist_one(candle):
        persisted_one.append(candle)

    async def persist_many(candles):
        persisted_batch.extend(candles)

    monkeypatch.setattr("app.history.fetch_history_for_instrument", fake_fetch)
    counts = await warmup_history(
        "token", ["NSE_EQ|TEST"], persist_one, persist_many=persist_many
    )

    assert counts == {"NSE_EQ|TEST": 2}
    assert persisted_one == []
    assert persisted_batch == candle_rows
