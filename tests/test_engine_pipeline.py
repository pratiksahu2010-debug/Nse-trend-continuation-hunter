from datetime import datetime, timedelta, timezone

import pytest

from app import engine
from app.strategy import Candidate
from app.streamer import UpstoxMarketStreamer
from app.upstox_feed import ClosedFiveMinuteBuilder


def _rows(end):
    # 70 bars on the prior NSE session plus 20 bars on the current session.
    previous_day = end.date() - timedelta(days=1)
    prior_start = datetime.combine(previous_day, datetime.min.time(), tzinfo=timezone.utc) + timedelta(hours=3, minutes=45)
    current_start = datetime.combine(end.date(), datetime.min.time(), tzinfo=timezone.utc) + timedelta(hours=3, minutes=45)
    stamps = [prior_start + timedelta(minutes=5 * i) for i in range(70)]
    stamps.extend(current_start + timedelta(minutes=5 * i) for i in range(20))
    assert stamps[-1] == end
    return [{
        "candle_start": stamp,
        "open": 100.0,
        "high": 102.0,
        "low": 99.0,
        "close": 101.0,
        "volume": 1000,
    } for stamp in stamps]


def _candidate(stamp):
    return Candidate(
        symbol="RELIANCE",
        module="A_TREND_CONTINUATION",
        direction="CALL",
        score=82,
        candle_time=stamp,
        reference_entry=101.0,
        underlying_stop=99.0,
        target1=103.0,
        target2=105.0,
        adx=25.0,
        rvol=1.9,
        ema9=100.8,
        ema21=100.2,
        vwap=100.0,
        context15="BULL",
        reasons=["test candidate"],
    )


@pytest.mark.asyncio
async def test_fresh_completed_candle_runs_enabled_modules_and_persists_candidates(monkeypatch):
    stamp = datetime(2026, 12, 17, 5, 20, tzinfo=timezone.utc)
    candle = type("ClosedCandle", (), {"start": stamp})()
    rows = _rows(stamp)
    persisted = []

    async def recent(_instrument, limit):
        assert limit == 220
        return rows

    async def insert(candidate, instrument_key):
        persisted.append((candidate, instrument_key))
        return f"signal-{len(persisted)}"

    monkeypatch.setattr(engine, "_inside_signal_window", lambda _: True)
    monkeypatch.setattr(engine, "_fresh_closed_candle", lambda _: True)
    monkeypatch.setattr(engine, "recent_candles", recent)
    monkeypatch.setattr(engine, "insert_signal", insert)
    monkeypatch.setattr(engine.settings, "enable_module_a", True)
    monkeypatch.setattr(engine.settings, "enable_module_b", True)
    monkeypatch.setattr(engine.settings, "min_score", 75)
    monkeypatch.setattr(engine, "evaluate", lambda frame, symbol, score: [_candidate(stamp)])
    monkeypatch.setattr(engine, "evaluate_consolidation", lambda frame, symbol, score: [])

    created = await engine.process_closed_candle("NSE_EQ|RELIANCE", "RELIANCE", candle)

    assert created == 1
    assert len(persisted) == 1
    assert persisted[0][1] == "NSE_EQ|RELIANCE"
    assert persisted[0][0].direction == "CALL"


@pytest.mark.asyncio
async def test_gap_in_recent_window_fails_closed_without_signal_creation(monkeypatch):
    stamp = datetime(2026, 12, 17, 5, 20, tzinfo=timezone.utc)
    candle = type("ClosedCandle", (), {"start": stamp})()
    rows = _rows(stamp)
    rows[40]["candle_start"] += timedelta(minutes=5)
    inserted = []

    async def recent(_instrument, limit):
        return rows

    async def insert(*args, **kwargs):
        inserted.append(args)
        return "should-not-exist"

    monkeypatch.setattr(engine, "_inside_signal_window", lambda _: True)
    monkeypatch.setattr(engine, "_fresh_closed_candle", lambda _: True)
    monkeypatch.setattr(engine, "recent_candles", recent)
    monkeypatch.setattr(engine, "insert_signal", insert)
    monkeypatch.setattr(engine.settings, "enable_module_a", True)
    monkeypatch.setattr(engine.settings, "enable_module_b", True)

    created = await engine.process_closed_candle("NSE_EQ|RELIANCE", "RELIANCE", candle)

    assert created == 0
    assert inserted == []


@pytest.mark.asyncio
async def test_telegram_outbox_success_and_failure_are_reported(monkeypatch):
    candidate = _candidate(datetime(2026, 12, 17, 5, 20, tzinfo=timezone.utc))
    payload = candidate.payload()
    items = [
        {"signal_id": "sent-id", "payload": payload},
        {"signal_id": "failed-id", "payload": payload},
    ]
    outcomes = []
    marked_sent = []
    marked_failed = []

    async def pending():
        return items

    async def notify(_candidate, signal_id):
        return signal_id == "sent-id"

    async def mark_sent(signal_id):
        marked_sent.append(signal_id)

    async def mark_failed(signal_id, reason):
        marked_failed.append(signal_id)

    monkeypatch.setattr(engine.settings, "telegram_bot_token", "configured")
    monkeypatch.setattr(engine.settings, "telegram_chat_id", "configured")
    monkeypatch.setattr(engine, "pending_alerts", pending)
    monkeypatch.setattr(engine, "notify", notify)
    monkeypatch.setattr(engine, "mark_alert_sent", mark_sent)
    monkeypatch.setattr(engine, "mark_alert_failed", mark_failed)

    sent = await engine.deliver_pending_alerts(on_result=outcomes.append)

    assert sent == 1
    assert marked_sent == ["sent-id"]
    assert marked_failed == ["failed-id"]
    assert outcomes == ["sent", "failed"]


@pytest.mark.asyncio
async def test_upstox_v3_message_to_closed_candle_to_signal_persistence(monkeypatch):
    instrument = "NSE_EQ|RELIANCE"
    builder = ClosedFiveMinuteBuilder()
    closed = []

    def on_minute(key, minute):
        closed.extend(builder.on_minute(minute))

    streamer = UpstoxMarketStreamer("test-token", [instrument], on_minute)
    base = datetime(2026, 12, 17, 5, 20, tzinfo=timezone.utc)  # 10:50 IST
    for offset in range(6):
        stamp = base + timedelta(minutes=offset)
        row = {
            "interval": "I1",
            "ts": int(stamp.timestamp() * 1000),
            "open": 100 + offset,
            "high": 102 + offset,
            "low": 99 + offset,
            "close": 101 + offset,
            "vol": 1000 + offset,
        }
        streamer._on_message({
            "feeds": {
                instrument: {
                    "fullFeed": {
                        "marketFF": {
                            "marketOHLC": {"ohlc": [row]}
                        }
                    }
                }
            }
        })

    assert len(closed) == 1
    candle = closed[0]
    assert candle.start == base
    assert candle.open == 100
    assert candle.close == 105
    assert candle.volume == sum(1000 + n for n in range(5))

    rows = _rows(candle.start)
    persisted = []

    async def recent(_instrument, limit):
        return rows

    async def insert(candidate, instrument_key):
        persisted.append((candidate, instrument_key))
        return "signal-v3-pipeline"

    monkeypatch.setattr(engine, "_inside_signal_window", lambda _: True)
    monkeypatch.setattr(engine, "_fresh_closed_candle", lambda _: True)
    monkeypatch.setattr(engine, "recent_candles", recent)
    monkeypatch.setattr(engine, "insert_signal", insert)
    monkeypatch.setattr(engine.settings, "enable_module_a", True)
    monkeypatch.setattr(engine.settings, "enable_module_b", False)
    monkeypatch.setattr(engine.settings, "min_score", 75)
    monkeypatch.setattr(engine, "evaluate", lambda frame, symbol, score: [_candidate(candle.start)])
    monkeypatch.setattr(engine, "evaluate_consolidation", lambda frame, symbol, score: [])

    created = await engine.process_closed_candle(instrument, "RELIANCE", candle)

    assert created == 1
    assert persisted[0][1] == instrument
    assert persisted[0][0].candle_time == candle.start
