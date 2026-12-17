from datetime import datetime,timedelta,timezone
import pandas as pd
from app.strategy import evaluate, _fresh_breakout, _context15, _score_continuation
from app.consolidation import evaluate_consolidation, _trend_established

def frame(n=120):
    t=datetime(2026,1,1,tzinfo=timezone.utc); rows=[]
    for i in range(n):
        c=100+i*.12
        rows.append(dict(start=t+timedelta(minutes=5*i),open=c-.05,high=c+.2,low=c-.2,close=c,volume=1000+(i%7)*10))
    return pd.DataFrame(rows)

def test_insufficient_history():
    assert evaluate(frame(30),"NSE_EQ|TEST")==[]

def test_engines_return_lists():
    d=frame()
    assert isinstance(evaluate(d,"NSE_EQ|TEST"),list)
    assert isinstance(evaluate_consolidation(d,"NSE_EQ|TEST"),list)


def test_candidate_payload_is_json_serializable():
    import json
    from app.strategy import Candidate
    candidate = Candidate(
        "RELIANCE", "A_TREND_CONTINUATION", "CALL", 80,
        datetime(2026,1,1,tzinfo=timezone.utc), 100.0, 98.0, 102.0, 104.0,
        25.0, 1.4, 100.0, 99.0, 99.5, "BULL", ["test"]
    )
    encoded = json.dumps(candidate.payload())
    assert "2026-01-01T00:00:00+00:00" in encoded


def test_module_a_requires_fresh_break_not_repeated_leg_extension():
    fresh = pd.DataFrame({
        "high":[10,11,12,12.5,14],
        "low":[9,10,11,11.5,12],
        "close":[9.5,10.5,11.5,11.8,13.5],
    })
    repeated = pd.DataFrame({
        "high":[10,11,12,13,14],
        "low":[9,10,11,12,13],
        "close":[9.5,10.5,12.5,13.2,13.8],
    })
    assert _fresh_breakout(fresh,"CALL")
    assert not _fresh_breakout(repeated,"CALL")


def test_module_b_requires_pre_existing_directional_trend():
    bullish = pd.DataFrame({
        "ema9":[101,102,103],"ema21":[100,100.5,101],
        "close":[102,103,104],"vwap":[100,101,102],
        "di_plus":[25,27,29],"di_minus":[15,14,13],"adx":[20,21,22],
    })
    weak = bullish.copy()
    weak.loc[weak.index[-2:], "ema9"] = [99,99]
    assert _trend_established(bullish,"CALL")
    assert not _trend_established(weak,"CALL")

 
def test_15m_context_rejects_a_bucket_with_a_missing_5m_bar():
    data = frame(66)
    assert _context15(data) == "BULL"
    broken = data.drop(index=0).reset_index(drop=True)
    assert _context15(broken) == "INSUFFICIENT"


def test_dynamic_quality_score_makes_minimum_threshold_meaningful():
    from types import SimpleNamespace
    weak = SimpleNamespace(adx=20.5, rvol=1.05, close=100.8, ema9=100.0, atr=1.0)
    weak_prev = SimpleNamespace(adx=21.0)
    strong = SimpleNamespace(adx=32.0, rvol=2.0, close=100.5, ema9=100.0, atr=1.0)
    strong_prev = SimpleNamespace(adx=28.0)
    weak_score = _score_continuation(weak, weak_prev, "CALL", "NEUTRAL", 0.50)
    strong_score = _score_continuation(strong, strong_prev, "CALL", "BULL", 0.85)
    assert weak_score < 75
    assert strong_score >= 75
    assert strong_score > weak_score


def test_live_recent_window_rejects_missing_intraday_bar():
    from app.engine import _recent_window_is_contiguous
    base = datetime(2026, 12, 17, 3, 45, tzinfo=timezone.utc)
    good = [{"candle_start": base + timedelta(minutes=5 * i)} for i in range(5)]
    assert _recent_window_is_contiguous(good, required_bars=5)
    broken = good.copy()
    broken[2] = {"candle_start": base + timedelta(minutes=15)}
    assert not _recent_window_is_contiguous(broken, required_bars=5)


def test_live_recent_window_rejects_timezone_naive_and_off_session_bars():
    from app.engine import _recent_window_is_contiguous
    base = datetime(2026, 12, 17, 3, 45, tzinfo=timezone.utc)
    naive = [{"candle_start": base + timedelta(minutes=5 * i)} for i in range(4)]
    naive.append({"candle_start": datetime(2026, 12, 17, 4, 5)})
    assert not _recent_window_is_contiguous(naive, required_bars=5)
    outside = [{"candle_start": base + timedelta(minutes=5 * i)} for i in range(4)]
    outside.append({"candle_start": datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc)})
    assert not _recent_window_is_contiguous(outside, required_bars=5)
