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
