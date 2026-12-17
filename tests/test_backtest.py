from datetime import datetime, timedelta, timezone

import pandas as pd

from app.strategy import Candidate
from app.backtest import simulate_candidate


def candidate():
    return Candidate(
        "RELIANCE", "A_TREND_CONTINUATION", "CALL", 80,
        datetime(2026, 12, 17, 4, 0, tzinfo=timezone.utc),
        100.0, 98.0, 102.0, 104.0, 25.0, 1.4, 101.0, 100.0, 100.5,
        "BULL", ["test"]
    )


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
    future = pd.DataFrame([
        {"start": start, "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.5, "volume": 1000},
        {"start": next_day, "open": 101.0, "high": 102.0, "low": 100.0, "close": 101.5, "volume": 1000},
    ])
    trade = simulate_candidate(candidate(), future, cost_bps=0)
    assert trade is not None
    assert trade["exit_reason"] == "SESSION_END"
    assert trade["exit"] == 100.5

 
def test_backtest_rejects_missing_next_bar_and_stale_signal_entry():
    signal = candidate()
    gap = pd.DataFrame([{
        "start": datetime(2026, 12, 17, 4, 10, tzinfo=timezone.utc),
        "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.5, "volume": 1000
    }])
    assert simulate_candidate(signal, gap) is None
