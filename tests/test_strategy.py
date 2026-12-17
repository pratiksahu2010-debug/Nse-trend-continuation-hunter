from datetime import datetime,timedelta,timezone
import pandas as pd
from app.strategy import evaluate
from app.consolidation import evaluate_consolidation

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
