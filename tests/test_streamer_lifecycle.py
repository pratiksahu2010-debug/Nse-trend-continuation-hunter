import asyncio
from types import SimpleNamespace

import pytest

from app.streamer import UpstoxMarketStreamer


@pytest.mark.asyncio
async def test_connection_manager_calls_sdk_connect_once_and_leaves_reconnect_to_sdk():
    calls = []

    class FakeSdkStreamer:
        def connect(self):
            calls.append("connect")

    wrapper = UpstoxMarketStreamer.__new__(UpstoxMarketStreamer)
    wrapper.streamer = FakeSdkStreamer()
    wrapper._stopping = False
    wrapper.connected = False

    task = asyncio.create_task(wrapper._connection_loop())
    await asyncio.sleep(0.05)
    assert calls == ["connect"]

    wrapper._stopping = True
    await asyncio.wait_for(task, timeout=1)
    assert calls == ["connect"]
