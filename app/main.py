import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

import app.database as database
from app.config import settings
from app.database import init_db, close_db
from app.runtime import MarketRuntime

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)
runtime = MarketRuntime()


async def _initialize_runtime() -> None:
    """Initialize data-plane dependencies without blocking the HTTP listener."""
    runtime.initializing = True
    runtime.startup_error = None
    try:
        await init_db()
        await runtime.start()
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        runtime.startup_error = type(exc).__name__
        logger.exception("Background market runtime initialization failed; service remains live but not ready")
    finally:
        runtime.initializing = False


@asynccontextmanager
async def lifespan(app):
    settings.validate_runtime()
    startup_task = asyncio.create_task(
        _initialize_runtime(), name="market-runtime-initialization"
    )
    try:
        # Yield immediately so Uvicorn can bind the Render port. Database
        # setup, instrument resolution and historical warm-up happen in the
        # background; /health stays not_ready until they actually succeed.
        yield
    finally:
        startup_task.cancel()
        try:
            await startup_task
        except asyncio.CancelledError:
            pass
        await runtime.stop()
        await close_db()


app = FastAPI(title="NSE Trend Continuation Hunter", version="0.5.0", lifespan=lifespan)


@app.get("/ping")
async def ping():
    # Liveness only. Never scans, polls, creates alerts or claims feed readiness.
    return {"status": "ok", "mode": "SIGNAL_ONLY", "orders_enabled": False}


@app.get("/health")
async def health():
    ingestion = runtime.health()
    database_connected = database.pool is not None
    ready = bool(
        database_connected
        and runtime.started
        and ingestion["websocket_connected"]
        and ingestion["resolved_instruments"] > 0
    )
    return {
        "service": "ready" if ready else "not_ready",
        "database_configured": bool(settings.database_url),
        "database_connected": database_connected,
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
    return {"service": "NSE Trend Continuation Hunter", "version": "0.5.0"}
