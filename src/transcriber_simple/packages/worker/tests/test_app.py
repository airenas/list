"""Worker application supervision tests."""

import asyncio

import pytest
from common.config import NatsSettings
from common.worker.config import Settings, WorkerName
from pytest_nats import NatsServer
from worker.app import WorkerApp


async def test_worker_crash_stops_other_workers_and_closes_nats(
    nats_server: NatsServer, monkeypatch: pytest.MonkeyPatch
):
    started = asyncio.Event()
    stopped = asyncio.Event()

    class WaitingWorker:
        def __init__(self, settings, nats_, name):
            pass

        async def initialize(self):
            pass

        async def run(self, stop):
            started.set()
            try:
                await stop.wait()
            finally:
                stopped.set()

    class CrashingWorker(WaitingWorker):
        async def run(self, stop):
            await started.wait()
            raise RuntimeError("worker failed")

    monkeypatch.setattr(
        "worker.app.WORKERS",
        {WorkerName.START: WaitingWorker, WorkerName.CONVERT: CrashingWorker},
    )
    monkeypatch.setattr(
        asyncio.get_running_loop(), "add_signal_handler", lambda *args: None
    )
    app = WorkerApp(Settings(nats=NatsSettings(url=nats_server.url)))

    with pytest.raises(ExceptionGroup) as exc_info:
        await asyncio.wait_for(app.start(), timeout=10)

    assert any(str(exc) == "worker failed" for exc in exc_info.value.exceptions)
    assert stopped.is_set()
    assert app.nats.nats is not None and app.nats.nats.is_closed
