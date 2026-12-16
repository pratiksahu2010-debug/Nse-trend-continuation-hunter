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
