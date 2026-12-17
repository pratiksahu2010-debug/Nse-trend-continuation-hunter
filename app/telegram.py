import httpx
from app.config import settings

async def notify(s,signal_id):
 if not settings.telegram_bot_token or not settings.telegram_chat_id:return False
 side="🟩 BULLISH — CALL BIAS" if s.direction=="CALL" else "🟥 BEARISH — PUT BIAS"
 msg=(f"{side}\nUnderlying: {s.symbol}\nEngine: {s.module}\nScore: {s.score}/100\n"
      f"Underlying reference: {s.reference_entry:.2f}\nUnderlying SL: {s.underlying_stop:.2f}\n"
      f"Underlying T1: {s.target1:.2f} | T2: {s.target2:.2f}\nADX: {s.adx:.1f} | RVOL: {s.rvol:.2f}\n"
      f"EMA9: {s.ema9:.2f} | EMA21: {s.ema21:.2f} | VWAP: {s.vwap:.2f}\n"
      f"15m context: {s.context15}\nReasons: {', '.join(s.reasons)}\n"
      f"ID: {signal_id}\nUNDERLYING SIGNAL ONLY — no option contract, strike or premium selected.\nSIGNAL ONLY — NO ORDERS.")
 url=f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage"
 async with httpx.AsyncClient(timeout=12) as client:
  res=await client.post(url,json={"chat_id":settings.telegram_chat_id,"text":msg})
  res.raise_for_status()
  return res.json().get("ok",False)
