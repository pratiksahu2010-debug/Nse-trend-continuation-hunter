from app.runtime import MarketRuntime


def test_processing_health_starts_with_zeroed_counters():
    runtime = MarketRuntime()

    assert runtime.processing_health() == {
        "received_minute_updates": 0,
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
    assert health["processed_minute_updates"] == 11
    assert health["completed_5m_candles"] == 2
    assert health["strategy_invocations"] == 2
    assert health["signals_created"] == 1
    assert health["strategy_failures"] == 1
    assert health["telegram_delivery_attempts"] == 3
    assert health["telegram_deliveries_sent"] == 2
    assert health["telegram_delivery_failures"] == 1
    assert health["last_strategy_error"] == "ValueError"
