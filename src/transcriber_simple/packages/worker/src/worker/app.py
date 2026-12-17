"""Main worker application: transcriber worker in one async process."""

import asyncio
import signal

import torch
from common.logging_config import LoggerMixin, configure_logging, get_logger
from common.nats_queue import NatsQueue

from worker.config import Settings
from worker.transcriber_worker import TranscriberWorker

logger = get_logger(__name__)


class WorkerApp(LoggerMixin):
    def __init__(self, settings: Settings):
        self.settings = settings
        self.nats: NatsQueue = NatsQueue(settings.nats)

    async def start(self) -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, self._on_signal, sig, stop)

        self.logger.info("worker_app_starting")
        self.nats = await self.nats.startup()
        try:
            transcriber = TranscriberWorker(self.settings, self.nats)
            await transcriber.load_models()
            await transcriber.run(
                stop
            )  # returns after a signal, once the current job is done
        finally:
            await self.nats.close()
            self.logger.info("worker_stopped")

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
