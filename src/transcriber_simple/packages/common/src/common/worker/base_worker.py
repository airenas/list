"""Transcriber worker that processes transcription jobs from queue."""

import asyncio
from abc import ABC, abstractmethod

import nats.errors

from common.logging_config import LoggerMixin, get_logger
from common.models import JobStatus, QueueName, StreamName, TranscriptionJob, ErrorCode
from common.nats_queue import ACK_WAIT, NatsQueue
from common.worker.config import Settings

logger = get_logger(__name__)


class BaseWorker(LoggerMixin, ABC):

    def __init__(self, settings: Settings, nats_: NatsQueue, name: str = "worker"):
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

    @abstractmethod
    def queue(self) -> QueueName:
        """Return the queue to listen"""

    async def run(self, stop: asyncio.Event) -> None:
        """Fetch one job at a time until `stop` is set."""
        sub = await self.nats.pull_subscribe(
            stream=self.stream(),
            queue=self.queue(),
            durable=self.name,
            max_deliver=self.settings.worker.max_redeliver,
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

    async def _set_job_error(
        self,
        job_id: str,
        err_code: ErrorCode = ErrorCode.SERVICE_ERROR,
        e: Exception | str | None = None,
    ):
        """Set the job error code to SERVICE_ERROR in NATS."""

        if e is not None:
            err_str = str(e)
        else:
            err_str = await self.nats.get_tmp_error(job_id)
        await self.nats.set_job_error(job_id, err_code, err_str)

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
            await self._set_job_error(job_id, err_code=ErrorCode.SERVICE_ERROR, e=None)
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
                        await self._set_job_error(
                            job_id, err_code=ErrorCode.SERVICE_ERROR, e=None
                        )
                    finally:
                        await msg.ack()  # remove it from the queue for good
                else:
                    await self._set_tmp_error(job_id, e)
                    await msg.nak(delay=self.settings.worker.retry_delay)
        finally:
            keeper.cancel()

    @abstractmethod
    async def _process(self, job: TranscriptionJob) -> dict:
        pass

    async def _set_tmp_error(self, job_id: str, e: Exception):
        await self.nats.set_tmp_error(job_id, str(e))
