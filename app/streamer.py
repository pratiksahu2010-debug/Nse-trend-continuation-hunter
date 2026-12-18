from __future__ import annotations

import asyncio
import json
import logging
import re
import ssl
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

import httpx
import upstox_client
import websocket
from upstox_client.feeder.market_data_feeder_v3 import MarketDataFeederV3

from app.upstox_feed import extract_minute_candle

logger = logging.getLogger(__name__)
AUTHORIZE_URL = "https://api.upstox.com/v3/feed/market-data-feed/authorize"


class UpstoxAuthorizationError(RuntimeError):
    def __init__(self, status_code: int | None, reason: str):
        self.status_code = status_code
        super().__init__(reason)


def _get_authorized_redirect_uri(
    access_token: str,
    client_factory: Callable[..., Any] = httpx.Client,
) -> str:
    """Get a fresh V3 socket URL; never log or expose the returned URL."""
    with client_factory(timeout=httpx.Timeout(10.0, connect=5.0)) as client:
        response = client.get(
            AUTHORIZE_URL,
            headers={
                "Accept": "application/json",
                "Authorization": f"Bearer {access_token}",
            },
        )
    if response.status_code != 200:
        raise UpstoxAuthorizationError(
            response.status_code,
            f"Upstox V3 authorize endpoint returned HTTP {response.status_code}",
        )
    try:
        payload = response.json()
        uri = payload["data"]["authorized_redirect_uri"]
    except (ValueError, KeyError, TypeError):
        raise UpstoxAuthorizationError(
            response.status_code, "Upstox V3 authorize response was malformed"
        ) from None
    if payload.get("status") != "success" or not isinstance(uri, str) or not uri.startswith("wss://"):
        raise UpstoxAuthorizationError(
            response.status_code, "Upstox V3 authorize response did not contain a valid socket URL"
        )
    return uri


class _AuthorizedMarketDataFeederV3(MarketDataFeederV3):
    """Use Upstox's explicit V3 authorize endpoint instead of a hard-coded socket URL."""

    def __init__(self, *args, access_token: str, on_authorized=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.access_token = access_token
        self.on_authorized = on_authorized

    def connect(self):
        if self.ws and self.ws.sock and self.ws.sock.connected:
            return
        uri = _get_authorized_redirect_uri(self.access_token)
        if self.on_authorized:
            self.on_authorized()
        # The authorize response contains a short-lived, pre-authorized URI.
        # Do not attach or log the bearer token a second time.
        self.ws = websocket.WebSocketApp(
            uri,
            on_open=self.on_open,
            on_message=self.on_message,
            on_error=self.on_error,
            on_close=self.on_close,
        )
        self.connection_thread = threading.Thread(
            target=self.ws.run_forever,
            kwargs={
                "sslopt": {
                    "cert_reqs": ssl.CERT_REQUIRED,
                    "check_hostname": True,
                }
            },
            daemon=True,
            name="upstox-v3-websocket",
        )
        self.connection_thread.start()


class _AuthorizedMarketDataStreamerV3(upstox_client.MarketDataStreamerV3):
    """SDK message decoder/subscription manager with explicit V3 authorization."""

    def __init__(self, api_client, access_token: str, on_authorized=None, **kwargs):
        super().__init__(api_client, **kwargs)
        self.access_token = access_token
        self.on_authorized = on_authorized

    def connect(self):
        self.feeder = _AuthorizedMarketDataFeederV3(
            api_client=self.api_client,
            instrumentKeys=self.instrumentKeys,
            mode=self.mode,
            on_open=self.handle_open,
            on_message=self.handle_message,
            on_error=self.handle_error,
            on_close=self.handle_close,
            access_token=self.access_token,
            on_authorized=self.on_authorized,
        )
        self.feeder.connect()


def _safe_websocket_error(error: Any) -> str:
    """Reduce SDK/websocket errors to a safe status-only diagnostic."""
    match = re.search(r"\b(401|403|404|429|5\d\d)\b", str(error))
    if match:
        return f"websocket_http_{match.group(1)}"
    return f"websocket_error_{type(error).__name__}"


class UpstoxMarketStreamer:
    """Supervise one V3 socket at a time with bounded, indefinite backoff.

    The SDK's default reconnect loop is deliberately disabled here: it retries a
    finite number of times and then stops. Each supervisor attempt obtains a
    fresh authorized redirect URI and creates one socket. No polling loop or
    concurrent reconnect sockets are created.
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
        self.access_token = access_token
        self.instrument_keys = list(dict.fromkeys(instrument_keys))
        self.on_minute = on_minute
        self.on_gap = on_gap
        self.streamer = None
        self._connect_task: asyncio.Task | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._restart_event: asyncio.Event | None = None
        self._stop_event: asyncio.Event | None = None
        self.connected = False
        self._stopping = False
        self._was_connected = False
        self._auth_state = "not_checked"
        self._auth_http_status: int | None = None
        self._auth_checked_at: str | None = None
        self._last_error: str | None = None

    def _new_streamer(self):
        config = upstox_client.Configuration()
        config.access_token = self.access_token
        client = upstox_client.ApiClient(config)
        streamer = _AuthorizedMarketDataStreamerV3(
            client,
            access_token=self.access_token,
            instrumentKeys=self.instrument_keys,
            mode="full",
            on_authorized=self._on_authorized,
        )
        streamer.on("open", self._on_open)
        streamer.on("message", self._on_message)
        streamer.on("error", self._on_error)
        streamer.on("close", self._on_close)
        streamer.auto_reconnect(False)
        return streamer

    def _signal_restart(self):
        if self._loop and self._restart_event and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._restart_event.set)

    def _on_authorized(self):
        self._auth_state = "authorized"
        self._auth_http_status = 200
        self._auth_checked_at = datetime.now(timezone.utc).isoformat()
        self._last_error = None
        logger.info("Upstox V3 authorize endpoint accepted the configured access token")

    def _on_open(self, *args):
        self.connected = True
        self._was_connected = True
        self._last_error = None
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
        safe_error = _safe_websocket_error(error)
        self.connected = False
        self._last_error = safe_error
        logger.error("Upstox V3 feed error: %s", safe_error)
        self._signal_restart()

    def _on_close(self, *args):
        self.connected = False
        logger.warning("Upstox V3 feed closed; supervisor will obtain a fresh authorization")
        if self.on_gap:
            for key in self.instrument_keys:
                try:
                    self.on_gap(key)
                except Exception:
                    logger.exception("Failed to invalidate partial state for %s", key)
        self._signal_restart()

    async def _connection_loop(self) -> None:
        delay = 10.0
        while not self._stopping:
            if self._restart_event:
                self._restart_event.clear()
            self._was_connected = False
            self._auth_state = "checking"
            self._auth_http_status = None
            try:
                self.streamer = self._new_streamer()
                await asyncio.to_thread(self.streamer.connect)
                logger.info("Upstox V3 socket attempt started using a fresh authorized URI")
                if self._restart_event:
                    await self._restart_event.wait()
            except asyncio.CancelledError:
                raise
            except UpstoxAuthorizationError as exc:
                self._auth_state = "rejected" if exc.status_code in (401, 403) else "error"
                self._auth_http_status = exc.status_code
                self._auth_checked_at = datetime.now(timezone.utc).isoformat()
                self._last_error = (
                    f"authorize_http_{exc.status_code}"
                    if exc.status_code is not None
                    else "authorize_request_failed"
                )
                logger.error("Upstox V3 authorization preflight failed: %s", self._last_error)
            except Exception as exc:
                self._auth_state = "error" if self._auth_state == "checking" else self._auth_state
                self._last_error = f"connection_setup_{type(exc).__name__}"
                logger.exception("Upstox V3 connection setup failed: %s", self._last_error)

            if self._stopping:
                break
            was_connected = self._was_connected
            self.connected = False
            if self.streamer:
                try:
                    await asyncio.to_thread(self.streamer.disconnect)
                except Exception:
                    pass
                self.streamer = None
            if was_connected:
                delay = 10.0
            logger.warning("Upstox V3 supervisor retry scheduled in %.0f seconds", delay)
            if self._stop_event:
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=delay)
                except asyncio.TimeoutError:
                    pass
            delay = min(delay * 2.0, 300.0)

    async def start(self) -> None:
        if self._connect_task and not self._connect_task.done():
            return
        self._stopping = False
        self._loop = asyncio.get_running_loop()
        self._restart_event = asyncio.Event()
        self._stop_event = asyncio.Event()
        self._connect_task = asyncio.create_task(
            self._connection_loop(), name="upstox-v3-connection-supervisor"
        )
        await asyncio.sleep(0)

    async def stop(self) -> None:
        self._stopping = True
        if self._stop_event:
            self._stop_event.set()
        if self._restart_event:
            self._restart_event.set()
        if self.streamer:
            try:
                await asyncio.to_thread(self.streamer.disconnect)
            except Exception:
                pass
        if self._connect_task:
            try:
                await asyncio.wait_for(self._connect_task, timeout=8)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                self._connect_task.cancel()
                try:
                    await self._connect_task
                except asyncio.CancelledError:
                    pass
            self._connect_task = None
        self.connected = False
        self.streamer = None

    def diagnostics(self) -> dict:
        return {
            "authorization_status": self._auth_state,
            "authorization_http_status": self._auth_http_status,
            "authorization_checked_at": self._auth_checked_at,
            "last_connection_error": self._last_error,
        }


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
    if hasattr(message, "DESCRIPTOR"):
        from google.protobuf.json_format import MessageToDict
        value = MessageToDict(message, preserving_proto_field_name=False)
        if isinstance(value, dict):
            return value
    raise TypeError(f"Unsupported Upstox message type: {type(message).__name__}")
