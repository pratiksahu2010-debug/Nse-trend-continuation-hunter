import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Response

import app.database as database
from app.config import settings
from app.database import init_db, close_db

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

# Keep the module import lightweight. The SDK/runtime import happens only
# after the HTTP listener is allowed to start.
runtime = None
startup_error: str | None = None


def _build_runtime():
    from app.runtime import MarketRuntime
    return MarketRuntime()


async def _initialize_runtime() -> None:
    global runtime, startup_error
    try:
        runtime = await asyncio.to_thread(_build_runtime)
        runtime.initializing = True
        runtime.startup_error = None
        await init_db()
        await runtime.start()
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        startup_error = type(exc).__name__
        if runtime is not None:
            runtime.startup_error = startup_error
        logger.exception("Background market runtime initialization failed; service remains live but not ready")
    finally:
        if runtime is not None:
            runtime.initializing = False


@asynccontextmanager
async def lifespan(app):
    global runtime, startup_error
    settings.validate_runtime()
    runtime = None
    startup_error = None
    startup_task = asyncio.create_task(
        _initialize_runtime(), name="market-runtime-initialization"
    )
    try:
        # Yield immediately. Importing the SDK, connecting to Neon, resolving
        # instruments and warming history all happen after Uvicorn can bind.
        yield
    finally:
        startup_task.cancel()
        try:
            await startup_task
        except asyncio.CancelledError:
            pass
        if runtime is not None:
            await runtime.stop()
        await close_db()


app = FastAPI(title="NSE Trend Continuation Hunter", version="0.5.1", lifespan=lifespan)


def _not_started_ingestion() -> dict:
    return {
        "feed_started": False,
        "initializing": True,
        "startup_error": startup_error,
        "websocket_connected": False,
        "upstox_connection_diagnostics": {"authorization_status": "not_started"},
        "resolved_instruments": 0,
        "historical_warmed_instruments": 0,
        "historical_candle_counts": {},
        "unresolved_symbols": [],
        "fresh_instruments": 0,
        "queued_ticks": 0,
        "last_tick_utc": None,
    }


@app.get("/ping")
async def ping():
    # Liveness only. Never scans, polls, creates alerts or claims feed readiness.
    return {"status": "ok", "mode": "SIGNAL_ONLY", "orders_enabled": False}


@app.get("/health")
async def health():
    ingestion = runtime.health() if runtime is not None else _not_started_ingestion()
    database_connected = database.pool is not None
    market_processing = runtime.processing_health() if runtime is not None else None
    ready = bool(
        database_connected
        and runtime is not None
        and runtime.started
        and ingestion["websocket_connected"]
        and ingestion["resolved_instruments"] > 0
        and market_processing
        and market_processing["market_worker_running"]
        and market_processing["telegram_worker_running"]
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
        "strategy_engine_enabled": bool(runtime is not None and runtime.started),
        "market_processing": market_processing if market_processing is not None else {
            "received_minute_updates": 0,
            "discarded_minute_updates": 0,
            "queue_drops": 0,
            "persistence_failures": 0,
            "last_persistence_error": None,
            "ingestion_failures": 0,
            "last_ingestion_error": None,
            "market_worker_running": False,
            "telegram_worker_running": False,
            "queue_depth": 0,
            "processed_minute_updates": 0,
            "completed_5m_candles": 0,
            "strategy_invocations": 0,
            "signals_created": 0,
            "strategy_failures": 0,
            "telegram_delivery_attempts": 0,
            "telegram_deliveries_sent": 0,
            "telegram_delivery_failures": 0,
            "last_telegram_delivery_utc": None,
            "last_completed_candle_utc": None,
            "last_strategy_invocation_utc": None,
            "last_strategy_error": None,
        },
        "telegram_alerts_enabled": bool(settings.telegram_bot_token and settings.telegram_chat_id),
    }


@app.get("/")
async def root():
    return {"service": "NSE Trend Continuation Hunter", "version": "0.5.1"}


@app.head("/")
async def root_head():
    # Render and generic HTTP probes may issue HEAD before GET.
    return Response(status_code=200)
