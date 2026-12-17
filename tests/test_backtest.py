from datetime import datetime, timedelta, timezone

import pandas as pd

from app.strategy import Candidate
from app.backtest import (
    build_combined_portfolio, prepare_symbol_frame, simulate_candidate,
)


def candidate():
    return Candidate(
        "RELIANCE", "A_TREND_CONTINUATION", "CALL", 80,
        datetime(2026, 12, 17, 4, 0, tzinfo=timezone.utc),
        100.0, 98.0, 102.0, 104.0, 25.0, 1.4, 101.0, 100.0, 100.5,
        "BULL", ["test"]
    )


def future_bars(starts):
    return pd.DataFrame([{
        "start": start, "open": 100.0, "high": 101.0,
        "low": 99.0, "close": 100.5, "volume": 1000
    } for start in starts])


def test_backtest_enters_next_bar_and_resolves_same_bar_stop_first():
    start = datetime(2026, 12, 17, 4, 5, tzinfo=timezone.utc)
    future = pd.DataFrame([{
        "start": start, "open": 100.0, "high": 105.0,
        "low": 97.0, "close": 103.0, "volume": 1000
    }])
    trade = simulate_candidate(candidate(), future, cost_bps=0)
    assert trade is not None
    assert trade["entry"] == 100.0
    assert trade["exit"] == 98.0
    assert trade["exit_reason"] == "STOP"
    assert trade["net_r"] == -1.0


def test_backtest_marks_session_end_instead_of_holding_overnight():
    start = datetime(2026, 12, 17, 4, 5, tzinfo=timezone.utc)
    next_day = start + timedelta(days=1)
    future = future_bars([start, next_day])
    trade = simulate_candidate(candidate(), future, cost_bps=0)
    assert trade is not None
    assert trade["exit_reason"] == "SESSION_END"
    assert trade["exit"] == 100.5


def test_backtest_exits_at_previous_close_when_intraday_data_gap_occurs():
    start = datetime(2026, 12, 17, 4, 5, tzinfo=timezone.utc)
    gap = start + timedelta(minutes=10)
    future = future_bars([start, gap])
    trade = simulate_candidate(candidate(), future, cost_bps=0)
    assert trade is not None
    assert trade["exit_reason"] == "DATA_GAP"
    assert trade["exit"] == 100.5


def test_backtest_rejects_missing_next_bar_and_stale_signal_entry():
    gap = future_bars([datetime(2026, 12, 17, 4, 10, tzinfo=timezone.utc)])
    assert simulate_candidate(candidate(), gap) is None


def test_prepare_symbol_frame_rejects_bad_ohlcv_and_out_of_session_rows():
    starts = [
        datetime(2026, 12, 17, 3, 45, tzinfo=timezone.utc),  # 09:15 IST
        datetime(2026, 12, 17, 3, 50, tzinfo=timezone.utc),  # 09:20 IST
        datetime(2026, 12, 17, 3, 55, tzinfo=timezone.utc),  # 09:25 IST
        datetime(2026, 12, 17, 4, 0, tzinfo=timezone.utc),   # 09:30 IST
        datetime(2026, 12, 17, 4, 5, tzinfo=timezone.utc),   # 09:35 IST
    ]
    data = pd.DataFrame([{
        "symbol": "RELIANCE", "start": start, "open": 100.0,
        "high": 101.0, "low": 99.0, "close": 100.5, "volume": 1000
    } for start in starts])
    data.loc[1, "high"] = 90.0
    data.loc[2, "volume"] = float("nan")
    data.loc[3, "start"] = datetime(2026, 12, 17, 3, 42, tzinfo=timezone.utc)
    valid, rejected = prepare_symbol_frame(data)
    assert len(valid) == 2
    assert rejected == 3


def test_combined_portfolio_does_not_double_count_overlapping_module_events():
    start = datetime(2026, 12, 17, 4, 5, tzinfo=timezone.utc).isoformat()
    end = datetime(2026, 12, 17, 4, 30, tzinfo=timezone.utc).isoformat()
    later = datetime(2026, 12, 17, 4, 35, tzinfo=timezone.utc).isoformat()
    trades = [
        {"symbol":"RELIANCE","module":"A","score":80,"entry_time":start,"exit_time":end},
        {"symbol":"RELIANCE","module":"B","score":85,"entry_time":start,"exit_time":end},
        {"symbol":"RELIANCE","module":"A","score":90,"entry_time":later,"exit_time":end},
    ]
    selected = build_combined_portfolio(trades)
    assert len(selected) == 2
    assert selected[0]["module"] == "B"

 
def test_prepare_symbol_frame_rejects_timezone_naive_timestamp():
    data = pd.DataFrame([{
        "symbol": "RELIANCE", "start": "2026-12-17T09:15:00",
        "open": 100.0, "high": 101.0, "low": 99.0,
        "close": 100.5, "volume": 1000
    }])
    valid, rejected = prepare_symbol_frame(data)
    assert valid.empty
    assert rejected == 1
