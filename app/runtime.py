from __future__ import annotations

import asyncio
import logging
import threading
from datetime import datetime, timezone

from app.config import settings
from app.database import insert_candle, insert_candles
from app.engine import alert_retry_loop, process_closed_candle
from app.instruments import resolve_symbols
from app.history import warmup_history
from app.streamer import UpstoxMarketStreamer
from app.upstox_feed import ClosedFiveMinuteBuilder

logger = logging.getLogger(__name__)


class MarketRuntime:
    """Live Upstox feed, completed-bar persistence, strategy evaluation and alerts."""

    def __init__(self):
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=10000)
        self.builder = ClosedFiveMinuteBuilder()
        self.streamer: UpstoxMarketStreamer | None = None
        self.worker: asyncio.Task | None = None
        self.alert_worker: asyncio.Task | None = None
        self.symbol_by_key: dict[str, str] = {}
        self.last_tick_at: dict[str, datetime] = {}
        self._tick_seq: dict[str, int] = {}
        self._drop_before: dict[str, int] = {}
        self._seq_lock = threading.Lock()
        self.received_minute_updates = 0
        self.discarded_minute_updates = 0
        self.queue_drops = 0
        self.persistence_failures = 0
        self.last_persistence_error: str | None = None
        self.ingestion_failures = 0
        self.last_ingestion_error: str | None = None
        self.processed_minute_updates = 0
        self.completed_5m_candles = 0
        self.strategy_invocations = 0
        self.signals_created = 0
        self.strategy_failures = 0
        self.telegram_delivery_attempts = 0
        self.telegram_deliveries_sent = 0
        self.telegram_delivery_failures = 0
        self.last_telegram_delivery_at: datetime | None = None
        self.last_completed_candle_at: datetime | None = None
        self.last_strategy_invocation_at: datetime | None = None
        self.last_strategy_error: str | None = None
        self.resolved_count = 0
        self.history_counts: dict[str, int] = {}
        self.unresolved: list[str] = []
        self.started = False
        self.initializing = False
        self.startup_error: str | None = None

    async def start(self) -> None:
        if not (settings.database_url and settings.upstox_access_token and settings.symbols):
            logger.warning(
                "Market ingestion disabled: DATABASE_URL, UPSTOX_ACCESS_TOKEN and WATCHLIST_SYMBOLS are required"
            )
            if settings.app_env.strip().lower() == "production":
                raise RuntimeError("Production market ingestion cannot start with incomplete configuration.")
            return

        resolved, self.unresolved = await resolve_symbols(settings.symbols)
        if not resolved:
            raise RuntimeError("Market ingestion not started: no watchlist instruments resolved")
        if self.unresolved and settings.app_env.strip().lower() == "production":
            raise RuntimeError(
                "Production watchlist contains unresolved instruments: "
                + ", ".join(self.unresolved)
            )
        self.resolved_count = len(resolved)
        self.symbol_by_key = {key: symbol for symbol, key in resolved.items()}

        self.history_counts = await warmup_history(
            settings.upstox_access_token,
            list(resolved.values()),
            insert_candle,
            persist_many=insert_candles,
        )
        insufficient = {
            key: count for key, count in self.history_counts.items() if count < 90
        }
        if insufficient and settings.app_env.strip().lower() == "production":
            raise RuntimeError(
                "Production warm-up incomplete; fewer than 90 completed 5m candles for: "
                + ", ".join(sorted(insufficient))
            )

        loop = asyncio.get_running_loop()

        def reset_after_gap(key):
            with self._seq_lock:
                barrier = self._tick_seq.get(key, 0)

            def reset():
                self._drop_before[key] = max(self._drop_before.get(key, 0), barrier)
                self.builder.reset(key)

            loop.call_soon_threadsafe(reset)

        def enqueue_minute(key, minute):
            with self._seq_lock:
                seq = self._tick_seq.get(key, 0) + 1
                self._tick_seq[key] = seq
                self.received_minute_updates += 1

            def put():
                try:
                    self.queue.put_nowait((key, minute, seq))
                except asyncio.QueueFull:
                    self._drop_before[key] = max(self._drop_before.get(key, 0), seq)
                    self.queue_drops += 1
                    self.discarded_minute_updates += 1
                    self.builder.reset(key)
                    logger.error("Market tick queue full; invalidated buffered ticks for %s", key)

            loop.call_soon_threadsafe(put)

        self.streamer = UpstoxMarketStreamer(
            settings.upstox_access_token,
            list(resolved.values()),
            enqueue_minute,
            on_gap=reset_after_gap,
        )
        self.worker = asyncio.create_task(self._consume(), name="market-candle-persistence")
        await self.streamer.start()
        self.alert_worker = asyncio.create_task(
            alert_retry_loop(on_result=self._record_alert_result),
            name="telegram-alert-retry",
        )

        # Keep the HTTP process available for diagnostics even if Upstox is
        # temporarily refusing the WebSocket. The SDK owns reconnect attempts;
        # /health remains not_ready until a real socket connection is restored.
        self.started = True
        deadline = asyncio.get_running_loop().time() + 30.0
        while not self.streamer.connected and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.25)
        if not self.streamer.connected:
            logger.error(
                "Upstox V3 WebSocket is still disconnected after 30 seconds; "
                "runtime remains degraded and /health will report not_ready"
            )
            return

        logger.info("Market ingestion connected for %d resolved instruments", self.resolved_count)

    def _record_alert_result(self, result: str) -> None:
        self.telegram_delivery_attempts += 1
        self.last_telegram_delivery_at = datetime.now(timezone.utc)
        if result == "sent":
            self.telegram_deliveries_sent += 1
        else:
            self.telegram_delivery_failures += 1

    async def _consume(self) -> None:
        while True:
            key, minute, seq = await self.queue.get()
            try:
                if seq <= self._drop_before.get(key, 0):
                    self.discarded_minute_updates += 1
                    self.builder.reset(key)
                    continue
                self.last_tick_at[key] = datetime.now(timezone.utc)
                self.processed_minute_updates += 1
                for candle in self.builder.on_minute(minute):
                    try:
                        await insert_candle(candle)
                    except Exception as exc:
                        self.persistence_failures += 1
                        self.last_persistence_error = type(exc).__name__
                        logger.exception("Failed to persist closed 5m candle for %s", key)
                        self.builder.reset(key)
                        continue
                    self.completed_5m_candles += 1
                    self.last_completed_candle_at = candle.start
                    logger.info("Persisted closed 5m candle %s %s", key, candle.start.isoformat())
                    try:
                        self.strategy_invocations += 1
                        created = await process_closed_candle(key, self.symbol_by_key.get(key, key), candle)
                        self.signals_created += created
                        self.last_strategy_invocation_at = datetime.now(timezone.utc)
                        self.last_strategy_error = None
                    except Exception as exc:
                        self.strategy_failures += 1
                        self.last_strategy_error = type(exc).__name__
                        logger.exception("Strategy evaluation failed for %s at %s", key, candle.start.isoformat())
            except Exception as exc:
                self.ingestion_failures += 1
                self.last_ingestion_error = type(exc).__name__
                logger.exception("Failed to process market data for %s", key)
                self.builder.reset(key)
            finally:
                self.queue.task_done()

    async def stop(self) -> None:
        try:
            if self.streamer:
                await self.streamer.stop()
        except Exception:
            logger.exception("Error while stopping Upstox streamer")
        finally:
            for task in (self.worker, self.alert_worker):
                if task:
                    task.cancel()
                    try:
                        await task
                    except asyncio.CancelledError:
                        pass
            self.started = False

    def processing_health(self) -> dict:
        return {
            "received_minute_updates": self.received_minute_updates,
            "discarded_minute_updates": self.discarded_minute_updates,
            "queue_drops": self.queue_drops,
            "persistence_failures": self.persistence_failures,
            "last_persistence_error": self.last_persistence_error,
            "ingestion_failures": self.ingestion_failures,
            "last_ingestion_error": self.last_ingestion_error,
            "market_worker_running": bool(self.worker and not self.worker.done()),
            "telegram_worker_running": bool(self.alert_worker and not self.alert_worker.done()),
            "queue_depth": self.queue.qsize(),
            "processed_minute_updates": self.processed_minute_updates,
            "completed_5m_candles": self.completed_5m_candles,
            "strategy_invocations": self.strategy_invocations,
            "signals_created": self.signals_created,
            "strategy_failures": self.strategy_failures,
            "telegram_delivery_attempts": self.telegram_delivery_attempts,
            "telegram_deliveries_sent": self.telegram_deliveries_sent,
            "telegram_delivery_failures": self.telegram_delivery_failures,
            "last_telegram_delivery_utc": self.last_telegram_delivery_at.isoformat() if self.last_telegram_delivery_at else None,
            "last_completed_candle_utc": self.last_completed_candle_at.isoformat() if self.last_completed_candle_at else None,
            "last_strategy_invocation_utc": self.last_strategy_invocation_at.isoformat() if self.last_strategy_invocation_at else None,
            "last_strategy_error": self.last_strategy_error,
        }

    def health(self) -> dict:
        now = datetime.now(timezone.utc)
        fresh = sum(
            1 for value in self.last_tick_at.values()
            if (now - value).total_seconds() <= settings.feed_stale_seconds
        )
        return {
            "feed_started": self.started,
            "initializing": self.initializing,
            "startup_error": self.startup_error,
            "websocket_connected": bool(self.streamer and self.streamer.connected),
            "upstox_connection_diagnostics": self.streamer.diagnostics() if self.streamer else {"authorization_status": "not_started"},
            "resolved_instruments": self.resolved_count,
            "historical_warmed_instruments": sum(1 for n in self.history_counts.values() if n >= 90),
            "historical_candle_counts": self.history_counts,
            "unresolved_symbols": self.unresolved,
            "fresh_instruments": fresh,
            "queued_ticks": self.queue.qsize(),
            "last_tick_utc": max(self.last_tick_at.values()).isoformat() if self.last_tick_at else None,
        }
