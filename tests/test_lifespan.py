import asyncio

import pytest

import app.main as main


@pytest.mark.asyncio
async def test_lifespan_binds_http_before_slow_database_initialization(monkeypatch):
    entered = asyncio.Event()
    started_runtime = []

    async def slow_init_db():
        entered.set()
        await asyncio.Event().wait()

    async def start_runtime():
        started_runtime.append(True)

    async def stop_runtime():
        return None

    async def close_database():
        return None

    monkeypatch.setattr(main.settings.__class__, "validate_runtime", lambda self: None)
    monkeypatch.setattr(main, "init_db", slow_init_db)
    monkeypatch.setattr(main.runtime, "start", start_runtime)
    monkeypatch.setattr(main.runtime, "stop", stop_runtime)
    monkeypatch.setattr(main, "close_db", close_database)

    async with main.lifespan(main.app):
        await asyncio.wait_for(entered.wait(), timeout=1)
        assert started_runtime == []

    assert started_runtime == []


@pytest.mark.asyncio
async def test_runtime_initialization_failure_is_captured_without_crashing_lifespan(monkeypatch):
    async def fail_init_db():
        raise RuntimeError("database unavailable")

    async def stop_runtime():
        return None

    async def close_database():
        return None

    monkeypatch.setattr(main.settings.__class__, "validate_runtime", lambda self: None)
    monkeypatch.setattr(main, "init_db", fail_init_db)
    monkeypatch.setattr(main.runtime, "stop", stop_runtime)
    monkeypatch.setattr(main, "close_db", close_database)

    async with main.lifespan(main.app):
        for _ in range(10):
            if main.runtime.startup_error:
                break
            await asyncio.sleep(0)
        assert main.runtime.startup_error == "RuntimeError"
        assert main.runtime.initializing is False
