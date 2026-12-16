import asyncpg
from app.config import settings

pool=None
SCHEMA="""
CREATE TABLE IF NOT EXISTS candles(
 instrument_key TEXT NOT NULL, candle_start TIMESTAMPTZ NOT NULL,
 open DOUBLE PRECISION NOT NULL, high DOUBLE PRECISION NOT NULL,
 low DOUBLE PRECISION NOT NULL, close DOUBLE PRECISION NOT NULL,
 volume DOUBLE PRECISION NOT NULL,
 PRIMARY KEY(instrument_key,candle_start));
CREATE TABLE IF NOT EXISTS signals(
 id BIGSERIAL PRIMARY KEY, instrument_key TEXT NOT NULL, module TEXT NOT NULL,
 direction TEXT NOT NULL, score INTEGER NOT NULL, candle_time TIMESTAMPTZ NOT NULL,
 payload JSONB NOT NULL, status TEXT NOT NULL DEFAULT 'DETECTED',
 created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
 UNIQUE(instrument_key,module,direction,candle_time));
CREATE INDEX IF NOT EXISTS signals_created_idx ON signals(created_at DESC);
CREATE INDEX IF NOT EXISTS signals_symbol_cooldown_idx ON signals(instrument_key,module,direction,created_at DESC);
"""
async def init_db():
 global pool
 if not settings.database_url: raise RuntimeError("DATABASE_URL missing")
 pool=await asyncpg.create_pool(settings.database_url,min_size=1,max_size=3,command_timeout=15,
                                server_settings={"application_name":"nse_trend_continuation_hunter"})
 async with pool.acquire() as c: await c.execute(SCHEMA)
async def close_db():
 if pool: await pool.close()
async def insert_candle(candle):
 async with pool.acquire() as c:
  await c.execute("""INSERT INTO candles VALUES($1,$2,$3,$4,$5,$6,$7)
  ON CONFLICT(instrument_key,candle_start) DO NOTHING""",
  candle.instrument_key,candle.start,candle.open,candle.high,candle.low,candle.close,candle.volume)
async def recent_candles(key,limit=180):
 async with pool.acquire() as c:
  rows=await c.fetch("""SELECT candle_start,open,high,low,close,volume FROM candles
  WHERE instrument_key=$1 ORDER BY candle_start DESC LIMIT $2""",key,limit)
 return list(reversed(rows))
async def insert_signal(s):
 import json
 async with pool.acquire() as c:
  async with c.transaction():
   # Durable cooldown survives Render restarts.
   recent=await c.fetchval("""SELECT EXISTS(SELECT 1 FROM signals WHERE instrument_key=$1
    AND module=$2 AND direction=$3 AND created_at>NOW()-($4 * INTERVAL '1 minute'))""",
    s.symbol,s.module,s.direction,settings.cooldown_minutes)
   if recent:return None
   row=await c.fetchrow("""INSERT INTO signals(instrument_key,module,direction,score,candle_time,payload)
    VALUES($1,$2,$3,$4,$5,$6::jsonb)
    ON CONFLICT(instrument_key,module,direction,candle_time) DO NOTHING RETURNING id""",
    s.symbol,s.module,s.direction,s.score,s.candle_time,json.dumps(s.payload()))
   return int(row["id"]) if row else None
