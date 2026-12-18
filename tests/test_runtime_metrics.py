import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

import app.runtime as runtime_module
from app.runtime import MarketRuntime


def test_processing_health_starts_with_zeroed_counters():
    runtime = MarketRuntime()

    assert runtime.processing_health() == {
        "received_minute_updates": 0,
        "discarded_minute_updates": 0,
        "queue_drops": 0,
        "persistence_failures": 0,
        "last_persistence_error": None,
        "ingestion_failures": 0,
        "last_ingestion_error": None,
        "market_worker_running": False,
        "telegram_worker_running": False,
        "queue_depth": 0,
        "processed_minute_updates": 0,
        "completed_5m_candles": 0,
        "strategy_invocations": 0,
        "signals_created": 0,
        "strategy_failures": 0,
        "telegram_delivery_attempts": 0,
        "telegram_deliveries_sent": 0,
        "telegram_delivery_failures": 0,
        "last_telegram_delivery_utc": None,
        "last_completed_candle_utc": None,
        "last_strategy_invocation_utc": None,
        "last_strategy_error": None,
    }


def test_processing_health_reports_runtime_counters():
    runtime = MarketRuntime()
    runtime.received_minute_updates = 12
    runtime.discarded_minute_updates = 1
    runtime.queue_drops = 1
    runtime.persistence_failures = 2
    runtime.last_persistence_error = "TimeoutError"
    runtime.ingestion_failures = 1
    runtime.last_ingestion_error = "ValueError"
    runtime.processed_minute_updates = 11
    runtime.completed_5m_candles = 2
    runtime.strategy_invocations = 2
    runtime.signals_created = 1
    runtime.strategy_failures = 1
    runtime.telegram_delivery_attempts = 3
    runtime.telegram_deliveries_sent = 2
    runtime.telegram_delivery_failures = 1
    runtime.last_strategy_error = "ValueError"

    health = runtime.processing_health()

    assert health["received_minute_updates"] == 12
    assert health["discarded_minute_updates"] == 1
    assert health["queue_drops"] == 1
    assert health["persistence_failures"] == 2
    assert health["last_persistence_error"] == "TimeoutError"
    assert health["ingestion_failures"] == 1
    assert health["last_ingestion_error"] == "ValueError"
    assert health["processed_minute_updates"] == 11
    assert health["completed_5m_candles"] == 2
    assert health["strategy_invocations"] == 2
    assert health["signals_created"] == 1
    assert health["strategy_failures"] == 1
    assert health["telegram_delivery_attempts"] == 3
    assert health["telegram_deliveries_sent"] == 2
    assert health["telegram_delivery_failures"] == 1
    assert health["last_strategy_error"] == "ValueError"


@pytest.mark.asyncio
async def test_runtime_consumer_counts_updates_candles_evaluations_and_signals(monkeypatch):
    runtime = MarketRuntime()
    key = "NSE_EQ|RELIANCE"
    candle = SimpleNamespace(start=datetime(2026, 12, 17, 5, 20, tzinfo=timezone.utc))
    minute = SimpleNamespace(start=candle.start)

    class OneCandleBuilder:
        def on_minute(self, _minute):
            return [candle]

        def reset(self, _key):
            pass

    runtime.builder = OneCandleBuilder()
    runtime.symbol_by_key[key] = "RELIANCE"

    async def persist(_candle):
        return None

    async def evaluate(_key, _symbol, _candle):
        return 1

    monkeypatch.setattr(runtime_module, "insert_candle", persist)
    monkeypatch.setattr(runtime_module, "process_closed_candle", evaluate)

    worker = asyncio.create_task(runtime._consume())
    try:
        with runtime._seq_lock:
            runtime._tick_seq[key] = 1
            runtime.received_minute_updates = 1
        await runtime.queue.put((key, minute, 1))
        await asyncio.wait_for(runtime.queue.join(), timeout=1)
    finally:
        worker.cancel()
        with pytest.raises(asyncio.CancelledError):
            await worker

    health = runtime.processing_health()
    assert health["received_minute_updates"] == 1
    assert health["processed_minute_updates"] == 1
    assert health["completed_5m_candles"] == 1
    assert health["strategy_invocations"] == 1
    assert health["signals_created"] == 1
    assert health["strategy_failures"] == 0
    assert health["persistence_failures"] == 0
    assert health["last_completed_candle_utc"] == candle.start.isoformat()


@pytest.mark.asyncio
async def test_runtime_counts_persistence_failure_and_keeps_worker_alive(monkeypatch):
    runtime = MarketRuntime()
    key = "NSE_EQ|RELIANCE"
    candle = SimpleNamespace(start=datetime(2026, 12, 17, 5, 20, tzinfo=timezone.utc))
    minute = SimpleNamespace(start=candle.start)

    class OneCandleBuilder:
        def on_minute(self, _minute):
            return [candle]

        def reset(self, _key):
            pass

    runtime.builder = OneCandleBuilder()

    async def fail_persist(_candle):
        raise TimeoutError("database unavailable")

    monkeypatch.setattr(runtime_module, "insert_candle", fail_persist)

    worker = asyncio.create_task(runtime._consume())
    try:
        with runtime._seq_lock:
            runtime._tick_seq[key] = 1
        await runtime.queue.put((key, minute, 1))
        await asyncio.wait_for(runtime.queue.join(), timeout=1)
        assert not worker.done()
    finally:
        worker.cancel()
        with pytest.raises(asyncio.CancelledError):
            await worker

    health = runtime.processing_health()
    assert health["persistence_failures"] == 1
    assert health["last_persistence_error"] == "TimeoutError"
    assert health["ingestion_failures"] == 0
    assert health["completed_5m_candles"] == 0
    assert health["strategy_invocations"] == 0
