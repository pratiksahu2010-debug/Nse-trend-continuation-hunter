from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from typing import Any

import upstox_client

from app.upstox_feed import extract_minute_candle

logger = logging.getLogger(__name__)


def _as_mapping(message: Any) -> dict:
    if isinstance(message, dict):
        return message
    if isinstance(message, (bytes, bytearray)):
        message = message.decode("utf-8")
    if isinstance(message, str):
        value = json.loads(message)
        if isinstance(value, dict):
            return value
        raise ValueError("Upstox stream message is not a JSON object")
    converter = getattr(message, "to_dict", None)
    if callable(converter):
        value = converter()
        if isinstance(value, dict):
            return value
    # Protobuf messages are supported without binding the parser to one
    # generated message class/version.
    if hasattr(message, "DESCRIPTOR"):
        from google.protobuf.json_format import MessageToDict
        value = MessageToDict(message, preserving_proto_field_name=False)
        if isinstance(value, dict):
            return value
    raise TypeError(f"Unsupported Upstox message type: {type(message).__name__}")


class UpstoxMarketStreamer:
    """Lifecycle wrapper around the official Upstox MarketDataStreamerV3.

    The SDK's connect() starts its own WebSocket background thread and returns;
    its built-in auto-reconnect owns reconnect attempts. Do not call connect()
    in a polling loop or it can create competing WebSocket connections.
    """

    def __init__(
        self,
        access_token: str,
        instrument_keys: list[str],
        on_minute: Callable[[str, Any], None],
        on_gap: Callable[[str], None] | None = None,
    ):
        if not access_token:
            raise ValueError("UPSTOX_ACCESS_TOKEN is required")
        if not instrument_keys:
            raise ValueError("At least one resolved Upstox instrument key is required")
        if len(instrument_keys) > 2000:
            raise ValueError("Upstox full-feed subscription limit exceeded (2000)")
        self.instrument_keys = list(dict.fromkeys(instrument_keys))
        self.on_minute = on_minute
        self.on_gap = on_gap
        config = upstox_client.Configuration()
        config.access_token = access_token
        client = upstox_client.ApiClient(config)
        self.streamer = upstox_client.MarketDataStreamerV3(
            client, instrumentKeys=self.instrument_keys, mode="full"
        )
        self.streamer.auto_reconnect(True, 5, 20)
        self.streamer.on("open", self._on_open)
        self.streamer.on("message", self._on_message)
        self.streamer.on("error", self._on_error)
        self.streamer.on("close", self._on_close)
        self.streamer.on("reconnecting", self._on_reconnecting)
        self.streamer.on("autoReconnectStopped", self._on_auto_reconnect_stopped)
        self._connect_task: asyncio.Task | None = None
        self.connected = False
        self._stopping = False

    def _on_open(self, *args):
        self.connected = True
        logger.info("Upstox V3 market feed connected; subscribed=%d", len(self.instrument_keys))

    def _on_message(self, message):
        try:
            payload = _as_mapping(message)
            feeds = payload.get("feeds", {})
            if not isinstance(feeds, dict):
                return
            for key, feed in feeds.items():
                if key not in self.instrument_keys or not isinstance(feed, dict):
                    continue
                minute = extract_minute_candle(key, feed)
                if minute is not None:
                    self.on_minute(key, minute)
        except Exception:
            logger.exception("Rejected malformed Upstox V3 market message")

    def _on_error(self, error, *args):
        logger.error("Upstox V3 feed error: %s", error)

    def _on_close(self, *args):
        self.connected = False
        logger.warning("Upstox V3 feed closed: %s", args)

    def _on_reconnecting(self, *args):
        self.connected = False
        logger.warning("Upstox V3 feed reconnecting; invalidating partial candle state")
        if self.on_gap:
            for key in self.instrument_keys:
                try:
                    self.on_gap(key)
                except Exception:
                    logger.exception("Failed to invalidate partial state for %s", key)

    def _on_auto_reconnect_stopped(self, *args):
        self.connected = False
        logger.error("Upstox V3 SDK exhausted its automatic reconnect attempts: %s", args)

    async def _connection_loop(self) -> None:
        """Start one SDK-managed connection and keep this lifecycle task alive."""
        try:
            await asyncio.to_thread(self.streamer.connect)
            logger.info("Upstox V3 connection manager started; SDK auto-reconnect is enabled")
            while not self._stopping:
                await asyncio.sleep(1)
        except asyncio.CancelledError:
            raise
        except Exception:
            self.connected = False
            logger.exception("Upstox V3 connection manager failed")

    async def start(self) -> None:
        if self._connect_task and not self._connect_task.done():
            return
        self._stopping = False
        self._connect_task = asyncio.create_task(
            self._connection_loop(), name="upstox-v3-connection-loop"
        )
        await asyncio.sleep(0)

    async def stop(self) -> None:
        self._stopping = True
        try:
            self.streamer.disconnect()
        finally:
            if self._connect_task:
                try:
                    await asyncio.wait_for(self._connect_task, timeout=5)
                except (asyncio.TimeoutError, Exception):
                    self._connect_task.cancel()
                self._connect_task = None
            self.connected = False
