"""Main worker application: transcriber worker in one async process."""

import asyncio
import signal

import torch
from common.logging_config import LoggerMixin, configure_logging, get_logger
from common.nats_queue import NatsQueue
from common.worker.base_worker import BaseWorker
from common.worker.config import Settings, WorkerName

from worker import TranscriberWorker
from worker.advisory_worker import AdvisoryWorker
from worker.convert_worker import ConvertWorker
from worker.result_make_worker import ResultMakeWorker
from worker.start_worker import StartWorker

logger = get_logger(__name__)

WORKERS: dict[WorkerName, type[BaseWorker]] = {
    WorkerName.START: StartWorker,
    WorkerName.TRANSCRIBER: TranscriberWorker,
    WorkerName.RESULT_MAKE: ResultMakeWorker,
    WorkerName.CONVERT: ConvertWorker,
}


class WorkerApp(LoggerMixin):
    def __init__(self, settings: Settings):
        self.settings = settings
        self.nats = NatsQueue(settings.nats)

    async def start(self) -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, self._on_signal, sig, stop)

        self.logger.info("worker_app_starting")
        self.nats = await self.nats.startup()
        try:
            workers = []
            for name, wrk in WORKERS.items():
                self.logger.info("starting_worker", worker=name.value)
                workers.append(wrk(self.settings, self.nats, name=name.value))
            workers.append(
                AdvisoryWorker(self.settings, self.nats, name=WorkerName.ADVISORY.value)
            )
            await asyncio.gather(*(w.initialize() for w in workers))
            await self._run_all(workers, stop)
        finally:
            await self.nats.close()
            self.logger.info("worker_stopped")

    async def _run_all(self, workers, stop: asyncio.Event) -> None:
        async def guarded(w: BaseWorker | AdvisoryWorker) -> None:
            try:
                await w.run(stop)
            except Exception:
                self.logger.exception("worker_crashed", worker=type(w).__name__)
                stop.set()  # tell the others to shut down
                raise

        async with asyncio.TaskGroup() as tg:  # Python 3.11+
            for w in workers:
                tg.create_task(guarded(w))

    def _on_signal(self, sig: signal.Signals, stop: asyncio.Event) -> None:
        self.logger.info("shutdown_signal_received", signal=sig.name)
        stop.set()


async def amain() -> None:
    settings = Settings()
    configure_logging(settings.worker.log_level)
    logger.info("worker_application_starting")

    logger.info("torch_threads_starting", num_threads=torch.get_num_threads())
    torch.set_num_threads(settings.worker.torch_threads)
    logger.info("torch_threads_set", num_threads=torch.get_num_threads())

    await WorkerApp(settings).start()


def main() -> None:
    asyncio.run(amain())


if __name__ == "__main__":
    main()
