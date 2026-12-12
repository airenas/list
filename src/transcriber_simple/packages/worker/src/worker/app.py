"""Main worker application that starts transcriber and cleaner workers."""

import multiprocessing
import os
import signal
import sys
import uuid
from typing import Optional

import torch

from common.logging_config import LoggerMixin, configure_logging, get_logger
from worker.base_worker import BaseWorker
from worker.cleaner_worker import CleanerWorker
from worker.config import Settings
from worker.transcriber_worker import TranscriberWorker

logger = get_logger(__name__)


def _reset_worker_process_signals() -> None:
    """Prevent worker children from inheriting the parent app's signal handler."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, signal.SIG_DFL)


def _install_worker_shutdown_handler(worker: BaseWorker) -> None:
    """Stop only this worker when its parent requests termination."""

    def handle_shutdown(signum, frame) -> None:
        worker.running = False

    signal.signal(signal.SIGTERM, handle_shutdown)


def _run_transcriber_process(worker_name: str) -> None:
    """Run transcriber worker in separate process.

    Args:
        worker_name: Unique name for this worker instance
    """
    _reset_worker_process_signals()
    settings = Settings()
    configure_logging(settings.worker.log_level)
    worker = TranscriberWorker(
        settings=settings,
        name=worker_name,
        queue_name="transcribe",
    )
    _install_worker_shutdown_handler(worker)
    worker.start()


def _run_cleaner_process(worker_name: str) -> None:
    """Run cleaner worker in separate process.

    Args:
        worker_name: Unique name for this worker instance
    """
    _reset_worker_process_signals()
    settings = Settings()
    configure_logging(settings.worker.log_level)
    worker = CleanerWorker(
        settings=settings,
        name=worker_name,
        queue_name="delete",
    )
    _install_worker_shutdown_handler(worker)
    worker.start()


class WorkerApp(LoggerMixin):
    """Main application that manages multiple workers."""

    def __init__(self, settings: Settings):
        """Initialize worker application."""
        self.settings = settings
        self.transcriber_process: Optional[multiprocessing.Process] = None
        self.cleaner_process: Optional[multiprocessing.Process] = None
        self.running = False

    def _setup_signals(self) -> None:
        """Setup signal handlers in main process.

        Must be called after __init__ but before starting worker processes.
        """
        signal.signal(signal.SIGTERM, self._handle_shutdown)
        signal.signal(signal.SIGINT, self._handle_shutdown)

    def start(self) -> None:
        """Start all workers in parallel processes."""
        try:
            self._setup_signals()

            self.logger.info(
                "worker_app_starting",
                transcriber_enabled=True,
                cleaner_enabled=True,
                redis_host=self.settings.redis.host,
                redis_port=self.settings.redis.port,
            )

            self.running = True

            # Generate unique worker names (hostname + uuid)
            hostname = os.getenv("HOSTNAME", "localhost")
            worker_id = str(uuid.uuid4())[:8]
            transcriber_name = f"transcriber-{hostname}-{worker_id}"
            cleaner_name = f"cleaner-{hostname}-{worker_id}"

            # Start both workers in separate processes
            self.transcriber_process = multiprocessing.Process(
                target=_run_transcriber_process,
                args=(transcriber_name,),
                name="transcriber-process",
                daemon=False,
            )
            self.cleaner_process = multiprocessing.Process(
                target=_run_cleaner_process,
                args=(cleaner_name,),
                name="cleaner-process",
                daemon=False,
            )

            self.logger.info("starting_worker_processes")
            self.transcriber_process.start()
            self.cleaner_process.start()

            self.logger.info(
                "worker_processes_started",
                transcriber_pid=self.transcriber_process.pid,
                cleaner_pid=self.cleaner_process.pid,
            )

            # Wait for processes to finish
            self.transcriber_process.join()
            self.cleaner_process.join()

        except KeyboardInterrupt:
            self.logger.info("keyboard_interrupt_received")
            self.stop()
        except Exception as e:
            self.logger.error("worker_app_failed", error=str(e), exc_info=True)
            self.stop()
            sys.exit(1)

    def stop(self) -> None:
        """Stop all workers gracefully."""
        self.logger.info("stopping_all_workers")
        self.running = False

        # Terminate processes gracefully
        if self.transcriber_process and self.transcriber_process.is_alive():
            self.logger.info("terminating_transcriber_process")
            self.transcriber_process.terminate()

        if self.cleaner_process and self.cleaner_process.is_alive():
            self.logger.info("terminating_cleaner_process")
            self.cleaner_process.terminate()

        # Wait for processes to finish gracefully (with timeout)
        if self.transcriber_process:
            self.transcriber_process.join(timeout=5)
            if self.transcriber_process.is_alive():
                self.logger.warning("transcriber_process_did_not_terminate")
                self.transcriber_process.kill()

        if self.cleaner_process:
            self.cleaner_process.join(timeout=5)
            if self.cleaner_process.is_alive():
                self.logger.warning("cleaner_process_did_not_terminate")
                self.cleaner_process.kill()

        self.logger.info("all_workers_stopped")
        sys.exit(0)

    def _handle_shutdown(self, signum, frame) -> None:
        """Handle shutdown signals.

        Args:
            signum: Signal number
            frame: Signal frame
        """
        self.logger.info("shutdown_signal_received", signal=signum)
        self.stop()


def main() -> None:
    """Main entry point for worker application."""
    settings = Settings()
    configure_logging(settings.worker.log_level)
    logger.info("worker_application_starting")

    logger.info("torch_threads_starting", num_threads=torch.get_num_threads())
    torch.set_num_threads(settings.worker.torch_threads)
    logger.info("torch_threads_set", num_threads=torch.get_num_threads())

    app = WorkerApp(settings)
    app.start()


if __name__ == "__main__":
    main()
