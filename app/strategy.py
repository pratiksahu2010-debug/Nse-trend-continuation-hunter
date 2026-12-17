from __future__ import annotations
from dataclasses import dataclass,asdict
from datetime import datetime
import pandas as pd
from app.indicators import calculate

@dataclass
class Candidate:
    symbol:str
    module:str
    direction:str
    score:int
    candle_time:datetime
    reference_entry:float
    underlying_stop:float
    target1:float
    target2:float
    adx:float
    rvol:float
    ema9:float
    ema21:float
    vwap:float
    context15:str
    reasons:list[str]
    def payload(self):
        data = asdict(self)
        data["candle_time"] = self.candle_time.isoformat()
        return data

def _context15(df):
    """Build 15m context only from three consecutive, completed 5m bars."""
    source = df.copy()
    source["start"] = pd.to_datetime(source["start"], utc=True)
    source = source.sort_values("start").drop_duplicates("start", keep="last").set_index("start")
    grouped = source.resample("15min", label="left", closed="left")
    rows = []
    for bucket, part in grouped:
        expected = pd.date_range(bucket, periods=3, freq="5min", tz="UTC")
        if len(part) != 3 or not part.index.equals(expected):
            continue
        rows.append({"start": bucket, "close": float(part.close.iloc[-1])})
    if len(rows) < 22:
        return "INSUFFICIENT"
    z = pd.DataFrame(rows).sort_values("start")
    e = z.close.ewm(span=21, adjust=False).mean()
    if z.close.iloc[-1] > e.iloc[-1] and e.iloc[-1] >= e.iloc[-2]:
        return "BULL"
    if z.close.iloc[-1] < e.iloc[-1] and e.iloc[-1] <= e.iloc[-2]:
        return "BEAR"
    return "NEUTRAL"
def _score_continuation(r, p, side: str, ctx: str, body: float) -> int:
    """Dynamic 100-point quality score; hard gates remain in each module."""
    aligned_context = (ctx == "BULL" and side == "CALL") or (ctx == "BEAR" and side == "PUT")
    score = 15  # EMA trend and structure (mandatory gate)
    score += 10  # VWAP alignment (mandatory gate)
    score += 10  # directional DI agreement (mandatory gate)
    score += 6 if r.adx < 25 else 10 if r.adx < 30 else 15
    score += 5 if r.adx > p.adx else 0
    score += 6 if r.rvol < 1.3 else 10 if r.rvol < 1.8 else 15
    score += 5 if body < 0.65 else 8 if body < 0.80 else 10
    score += 10 if aligned_context else 5
    extension = abs(float(r.close) - float(r.ema9)) / max(float(r.atr), 1e-9)
    score += 10 if extension <= 1.2 else 7 if extension <= 1.5 else 4
    return min(int(score), 100)


def _fresh_breakout(x: pd.DataFrame, side: str) -> bool:
    """Require a new 3-bar break, not another alert in an already extended leg."""
    if len(x) < 5:
        return False
    current = x.iloc[-1]
    previous = x.iloc[-2]
    if side == "CALL":
        current_level = float(x.high.iloc[-4:-1].max())
        previous_level = float(x.high.iloc[-5:-2].max())
        return float(current.close) > current_level and float(previous.close) <= previous_level
    current_level = float(x.low.iloc[-4:-1].min())
    previous_level = float(x.low.iloc[-5:-2].min())
    return float(current.close) < current_level and float(previous.close) >= previous_level


def evaluate(df:pd.DataFrame,symbol:str,min_score:int=75):
    if len(df)<90:return []
    x=calculate(df).dropna()
    if len(x)<30:return []
    r=x.iloc[-1]; p=x.iloc[-2]; ctx=_context15(df)
    if ctx=="INSUFFICIENT" or r.atr<=0 or r.adx<20 or r.rvol<1.0:return []
    bull=(r.ema9>r.ema21 and r.ema21>p.ema21 and r.close>r.vwap and r.di_plus>r.di_minus)
    bear=(r.ema9<r.ema21 and r.ema21<p.ema21 and r.close<r.vwap and r.di_minus>r.di_plus)
    body=abs(r.close-r.open)/max(float(r.high-r.low),1e-9)
    ext=abs(r.close-r.ema9)/r.atr
    out=[]
    for side,trend,breakout,ctx_ok in (
      ("CALL",bull,_fresh_breakout(x,"CALL"),ctx in ("BULL","NEUTRAL")),
      ("PUT",bear,_fresh_breakout(x,"PUT"),ctx in ("BEAR","NEUTRAL"))):
        if not (trend and breakout and ctx_ok and body>=.45 and ext<=1.8):continue
        score=_score_continuation(r,p,side,ctx,body)
        if score<min_score:continue
        if side=="CALL":
            stop=min(float(r.low),float(r.close-1.2*r.atr)); risk=float(r.close-stop)
            if risk<=0:continue
            t1,t2=float(r.close+risk),float(r.close+2*risk)
        else:
            stop=max(float(r.high),float(r.close+1.2*r.atr)); risk=float(stop-r.close)
            if risk<=0:continue
            t1,t2=float(r.close-risk),float(r.close-2*risk)
        out.append(Candidate(symbol,"A_TREND_CONTINUATION",side,int(score),
          pd.Timestamp(r.start).to_pydatetime(),float(r.close),stop,t1,t2,float(r.adx),
          float(r.rvol),float(r.ema9),float(r.ema21),float(r.vwap),ctx,
          ["EMA9/21 directional alignment","EMA21 slope confirmed","VWAP aligned",
           "DI direction confirmed","fresh close beyond prior 3-bar continuation level",
           "no EMA pullback requirement",f"15m context {ctx}",f"RVOL {r.rvol:.2f}"]))
    return out
