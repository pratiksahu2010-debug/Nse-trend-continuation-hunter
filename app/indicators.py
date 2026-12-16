from __future__ import annotations
import pandas as pd

def calculate(df: pd.DataFrame) -> pd.DataFrame:
    x=df.copy()
    for c in ("open","high","low","close","volume"):
        x[c]=pd.to_numeric(x[c],errors="coerce")
    x["start"]=pd.to_datetime(x["start"],utc=True)
    prev=x.close.shift(1)
    tr=pd.concat([x.high-x.low,(x.high-prev).abs(),(x.low-prev).abs()],axis=1).max(axis=1)
    x["ema9"]=x.close.ewm(span=9,adjust=False).mean()
    x["ema21"]=x.close.ewm(span=21,adjust=False).mean()
    x["atr"]=tr.ewm(alpha=1/14,adjust=False,min_periods=14).mean()
    up=x.high.diff(); dn=-x.low.diff()
    pdm=up.where((up>dn)&(up>0),0.0); mdm=dn.where((dn>up)&(dn>0),0.0)
    x["di_plus"]=100*pdm.ewm(alpha=1/14,adjust=False,min_periods=14).mean()/x.atr.replace(0,pd.NA)
    x["di_minus"]=100*mdm.ewm(alpha=1/14,adjust=False,min_periods=14).mean()/x.atr.replace(0,pd.NA)
    dx=100*(x.di_plus-x.di_minus).abs()/(x.di_plus+x.di_minus).replace(0,pd.NA)
    x["adx"]=dx.ewm(alpha=1/14,adjust=False,min_periods=14).mean()
    # Session VWAP resets at each Asia/Kolkata trading date.
    local_day=x.start.dt.tz_convert("Asia/Kolkata").dt.date
    typical=(x.high+x.low+x.close)/3
    pv=typical*x.volume
    cum_pv=pv.groupby(local_day).cumsum()
    cum_vol=x.volume.groupby(local_day).cumsum().replace(0,pd.NA)
    x["vwap"]=cum_pv/cum_vol
    x["rvol"]=x.volume/x.volume.rolling(20,min_periods=10).mean().shift(1).replace(0,pd.NA)
    return x
