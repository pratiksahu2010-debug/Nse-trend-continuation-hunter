from datetime import datetime, timezone
from app.engine import _fresh_closed_candle, _inside_signal_window


def test_signal_window_uses_completed_candle_close_time():
    # 09:25 IST candle closes at 09:30 IST and is eligible.
    start = datetime(2026,12,17,3,55,tzinfo=timezone.utc)
    assert _inside_signal_window(start)
    late = datetime(2026,12,17,9,55,tzinfo=timezone.utc)  # 15:30 IST close
    assert not _inside_signal_window(late)


def test_stale_closed_candle_is_rejected():
    start = datetime(2026,12,17,4,15,tzinfo=timezone.utc)
    now = datetime(2026,12,17,4,21,tzinfo=timezone.utc)
    assert not _fresh_closed_candle(start, now)
