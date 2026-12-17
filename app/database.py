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
CREATE TABLE IF NOT EXISTS telegram_outbox(
 signal_id BIGINT PRIMARY KEY REFERENCES signals(id) ON DELETE CASCADE,
 status TEXT NOT NULL DEFAULT 'PENDING',
 attempts INTEGER NOT NULL DEFAULT 0,
 next_attempt TIMESTAMPTZ NOT NULL DEFAULT NOW(),
 last_error TEXT,
 sent_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS telegram_outbox_pending_idx ON telegram_outbox(status,next_attempt);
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
async def insert_signal(s, instrument_key=None):
 import json
 key=instrument_key or s.symbol
 async with pool.acquire() as c:
  async with c.transaction():
   recent=await c.fetchval("""SELECT EXISTS(SELECT 1 FROM signals WHERE instrument_key=$1
    AND module=$2 AND direction=$3 AND created_at>NOW()-($4 * INTERVAL '1 minute'))""",
    key,s.module,s.direction,settings.cooldown_minutes)
   if recent:return None
   row=await c.fetchrow("""INSERT INTO signals(instrument_key,module,direction,score,candle_time,payload)
    VALUES($1,$2,$3,$4,$5,$6::jsonb)
    ON CONFLICT(instrument_key,module,direction,candle_time) DO NOTHING RETURNING id""",
    key,s.module,s.direction,s.score,s.candle_time,json.dumps(s.payload()))
   if not row:return None
   signal_id=int(row["id"])
   await c.execute("INSERT INTO telegram_outbox(signal_id) VALUES($1) ON CONFLICT DO NOTHING",signal_id)
   return signal_id

async def pending_alerts(limit=50):
 import json
 async with pool.acquire() as c:
  rows=await c.fetch("""SELECT o.signal_id,s.payload,o.attempts FROM telegram_outbox o
   JOIN signals s ON s.id=o.signal_id
   WHERE o.status='PENDING' AND o.next_attempt<=NOW()
   ORDER BY o.next_attempt,o.signal_id LIMIT $1""",limit)
 return [{"signal_id":int(r["signal_id"]),
          "payload":r["payload"] if isinstance(r["payload"],dict) else json.loads(r["payload"]),
          "attempts":r["attempts"]} for r in rows]

async def mark_alert_sent(signal_id):
 async with pool.acquire() as c:
  async with c.transaction():
   await c.execute("UPDATE telegram_outbox SET status='SENT',sent_at=NOW(),last_error=NULL WHERE signal_id=$1",signal_id)
   await c.execute("UPDATE signals SET status='ALERT_SENT' WHERE id=$1",signal_id)

async def mark_alert_failed(signal_id,error):
 async with pool.acquire() as c:
  async with c.transaction():
   await c.execute("""UPDATE telegram_outbox SET attempts=attempts+1,
    next_attempt=NOW()+make_interval(secs => LEAST(300.0,5.0*power(2,attempts))::double precision),
    last_error=$2 WHERE signal_id=$1 AND status='PENDING'""",signal_id,str(error)[:1000])
   await c.execute("UPDATE signals SET status='ALERT_PENDING' WHERE id=$1",signal_id)
