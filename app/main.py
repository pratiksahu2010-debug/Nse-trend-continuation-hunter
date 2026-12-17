import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.config import settings
from app.database import init_db, close_db
from app.runtime import MarketRuntime

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
runtime = MarketRuntime()


@asynccontextmanager
async def lifespan(app):
    settings.validate_runtime()
    try:
        await init_db()
        await runtime.start()
        yield
    finally:
        await runtime.stop()
        await close_db()


app = FastAPI(title="NSE Trend Continuation Hunter", version="0.4.0", lifespan=lifespan)


@app.get("/ping")
async def ping():
    # Render liveness endpoint only. Never scans, polls or creates alerts.
    return {"status": "ok", "mode": "SIGNAL_ONLY", "orders_enabled": False}


@app.get("/health")
async def health():
    ingestion = runtime.health()
    ready = bool(
        runtime.started
        and ingestion["websocket_connected"]
        and ingestion["resolved_instruments"] > 0
    )
    return {
        "service": "ready" if ready else "not_ready",
        "database_configured": bool(settings.database_url),
        "upstox_token_configured": bool(settings.upstox_access_token),
        "watchlist_count": len(settings.symbols),
        "signal_only": True,
        "orders_enabled": False,
        "market_ingestion": ingestion,
        "strategy_engine_enabled": runtime.started,
        "telegram_alerts_enabled": bool(settings.telegram_bot_token and settings.telegram_chat_id),
    }


@app.get("/")
async def root():
    return {"service": "NSE Trend Continuation Hunter", "version": "0.4.0"}
