import asyncio

import pytest

from app.streamer import UpstoxMarketStreamer, _safe_websocket_error


@pytest.mark.asyncio
async def test_supervisor_starts_one_socket_and_waits_for_disconnect_event():
    calls = []
    wrapper = UpstoxMarketStreamer.__new__(UpstoxMarketStreamer)
    wrapper._stopping = False
    wrapper._loop = asyncio.get_running_loop()
    wrapper._restart_event = asyncio.Event()
    wrapper._stop_event = asyncio.Event()
    wrapper._was_connected = False
    wrapper._auth_state = "not_checked"
    wrapper._auth_http_status = None
    wrapper._auth_checked_at = None
    wrapper._last_error = None
    wrapper.connected = False
    wrapper.streamer = None

    class FakeSdkStreamer:
        def connect(self):
            calls.append("connect")
            wrapper._signal_restart()

        def disconnect(self):
            calls.append("disconnect")

    wrapper._new_streamer = lambda: FakeSdkStreamer()

    task = asyncio.create_task(wrapper._connection_loop())
    await asyncio.sleep(0.05)
    assert calls == ["connect", "disconnect"]

    wrapper._stopping = True
    wrapper._stop_event.set()
    wrapper._restart_event.set()
    await asyncio.wait_for(task, timeout=1)
    assert calls == ["connect", "disconnect"]


def test_websocket_error_diagnostic_does_not_echo_sensitive_error_text():
    raw = "Handshake status 403 Forbidden Authorization: Bearer very-secret-token"
    assert _safe_websocket_error(raw) == "websocket_http_403"
    assert "very-secret-token" not in _safe_websocket_error(raw)
