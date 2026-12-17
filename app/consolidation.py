from __future__ import annotations
import pandas as pd
from app.strategy import Candidate,_context15
from app.indicators import calculate


def _trend_established(z: pd.DataFrame, direction: str) -> bool:
    """Require directional alignment before the breakout candle, not just after it."""
    if len(z) < 3:
        return False
    recent = z.tail(3)
    if direction == "CALL":
        aligned = (recent.ema9 > recent.ema21) & (recent.close > recent.vwap) & (recent.di_plus > recent.di_minus)
        slope = float(z.ema21.iloc[-1]) > float(z.ema21.iloc[0])
    else:
        aligned = (recent.ema9 < recent.ema21) & (recent.close < recent.vwap) & (recent.di_minus > recent.di_plus)
        slope = float(z.ema21.iloc[-1]) < float(z.ema21.iloc[0])
    return int(aligned.sum()) >= 2 and slope and float(recent.adx.iloc[-1]) >= 18


def evaluate_consolidation(df:pd.DataFrame,symbol:str,min_score:int=75):
    if len(df)<90:return []
    x=calculate(df).dropna()
    if len(x)<30:return []
    r=x.iloc[-1]; p=x.iloc[-2]; ctx=_context15(df)
    if ctx=="INSUFFICIENT" or r.atr<=0 or r.adx<20 or r.rvol<1.0:return []
    # 3–8 bars immediately before breakout candle form the consolidation.
    found=None
    for n in range(3,9):
        z=x.iloc[-n-1:-1]
        width=float(z.high.max()-z.low.min())
        if width<=1.25*float(r.atr):
            found=(n,float(z.high.max()),float(z.low.min()))
            break
    if not found:return []
    n,top,bottom=found
    body=abs(float(r.close-r.open))/max(float(r.high-r.low),1e-9)
    direction=None
    if _trend_established(z,"CALL") and r.close>top and r.ema9>r.ema21 and r.ema21>p.ema21 and r.close>r.vwap and r.di_plus>r.di_minus and ctx in ("BULL","NEUTRAL"):
        direction="CALL"
    elif _trend_established(z,"PUT") and r.close<bottom and r.ema9<r.ema21 and r.ema21<p.ema21 and r.close<r.vwap and r.di_minus>r.di_plus and ctx in ("BEAR","NEUTRAL"):
        direction="PUT"
    if not direction or body<.5 or abs(r.close-r.ema9)/r.atr>1.8:return []
    score=20+(15 if ctx in ("BULL","BEAR") else 7)+10+10+15+10+5
    score+=5 if r.adx>=25 else 0
    score+=5 if r.rvol>=1.3 else 0
    score+=5 if body>=.65 else 0
    score=min(int(score),100)
    if score<min_score:return []
    if direction=="CALL":
        stop=min(bottom,float(r.close-1.2*r.atr)); risk=float(r.close-stop)
        t1,t2=float(r.close+risk),float(r.close+2*risk)
    else:
        stop=max(top,float(r.close+1.2*r.atr)); risk=float(stop-r.close)
        t1,t2=float(r.close-risk),float(r.close-2*risk)
    if risk<=0:return []
    return [Candidate(symbol,"B_CONSOLIDATION_BREAKOUT",direction,score,pd.Timestamp(r.start).to_pydatetime(),
      float(r.close),stop,t1,t2,float(r.adx),float(r.rvol),float(r.ema9),float(r.ema21),float(r.vwap),ctx,
      [f"{n}-bar compact range", "confirmed close outside consolidation", "EMA/VWAP/DI aligned",f"RVOL {r.rvol:.2f}"])]
