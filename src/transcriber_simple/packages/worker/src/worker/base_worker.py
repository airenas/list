"""Transcriber worker that processes transcription jobs from queue."""

import asyncio
from abc import ABC, abstractmethod

import nats.errors

from common.logging_config import LoggerMixin, get_logger
from common.models import JobStatus, QueueName, StreamName, TranscriptionJob
from common.nats_queue import ACK_WAIT, NatsQueue
from worker.config import Settings

logger = get_logger(__name__)


class BaseWorker(LoggerMixin, ABC):

    def __init__(
            self,
            settings: Settings,
            nats_: NatsQueue,
            name: str = "worker"
    ):
        """Initialize transcriber worker.

        Args:
            settings: Settings object containing configuration
            nats_: NatsQueue object for NATS communication
            name: Name of the worker
        """
        # Initialize components once in constructor
        self.settings = settings
        self.nats = nats_
        self.name = name

    async def initialize(self):
        pass

    @abstractmethod
    def stream(self) -> StreamName:
        """Return the stream to listen"""
        pass

    @abstractmethod
    def queue(self) -> QueueName:
        """Return the queue to listen"""
        pass

    async def run(self, stop: asyncio.Event) -> None:
        """Fetch one job at a time until `stop` is set."""
        sub = await self.nats.pull_subscribe(
            stream=self.stream(), queue=self.queue(), durable=self.name
        )
        self.logger.info("started", durable=self.name)

        try:
            err_count = 0
            while not stop.is_set():
                try:
                    msgs = await sub.fetch(1, timeout=2)
                    err_count = 0
                except nats.errors.TimeoutError:
                    continue  # no job, check the stop flag again
                except Exception as e:
                    self.logger.error("fetch_failed", error=str(e))
                    await asyncio.sleep(1)  # avoid a hot loop while NATS reconnects
                    err_count += 1
                    if err_count > 20:
                        self.logger.error("too_many_fetch_errors", error=str(e))
                        break
                    continue

                for msg in msgs:
                    await self._handle(msg)
        finally:
            await sub.unsubscribe()

        self.logger.info("stopped", durable=self.name)

    async def _set_job_error(self, job_id: str, e: Exception):
        """Set job status to SERVICE_ERROR in NATS."""
        self.logger.error("job_processing_error", job_id=job_id, error=str(e))
        await self.nats.set_job_error(job_id, str(e))

    async def _set_job_status(
            self, job_id: str, status: JobStatus, progress: int | None = None
    ):
        """Set job status in NATS."""
        self.logger.info("job_status_update", job_id=job_id, status=status)
        await self.nats.set_job_status(job_id, status, progress)

    async def _keep_alive(self, msg, job_id: str, interval: float) -> None:
        """Tell the server the job is still running."""
        while True:
            await asyncio.sleep(interval)
            try:
                await msg.in_progress()
                self.logger.info("job_in_progress", job_id=job_id)
            except Exception as e:
                self.logger.warning("in_progress_failed", job_id=job_id, error=str(e))

    async def _handle(self, msg) -> None:
        job_id = msg.data.decode()
        attempt = msg.metadata.num_delivered  # 1, 2, 3 ...
        self.logger.info("job_received", job_id=job_id, attempt=attempt)
        if attempt > self.settings.worker.max_redeliver:
            self.logger.error(
                "job_exceeded_max_attempts", job_id=job_id, attempt=attempt
            )
            await self._set_job_error(
                job_id, Exception("Exceeded max redeliver attempts")
            )
            await msg.ack()  # remove it from the queue for good
            return
        keeper = asyncio.create_task(self._keep_alive(msg, job_id, ACK_WAIT / 3))
        try:
            try:
                job = await self.nats.get_job(job_id)
                if not job:
                    self.logger.error("job_not_found", job_id=job_id)
                    msg.ack()
                    return
                await self._process(job)
                self.logger.info("job_processed", job_id=job_id, worker=self.name)
                await msg.ack()
            except Exception as e:
                self.logger.error(
                    "job_failed",
                    job_id=job_id,
                    attempt=attempt,
                    error=str(e),
                    exc_info=True,
                )
                if attempt >= self.settings.worker.max_redeliver:
                    try:
                        await self._set_job_error(job_id, e)
                    finally:
                        await msg.ack()  # remove it from the queue for good
                else:
                    await msg.nak(delay=self.settings.worker.retry_delay)
        finally:
            keeper.cancel()

    @abstractmethod
    async def _process(self, job: TranscriptionJob) -> dict:
        pass
