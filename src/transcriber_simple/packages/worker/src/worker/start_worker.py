"""Transcriber worker that processes transcription jobs from queue."""

from common.logging_config import get_logger
from common.models import TranscriptionJob, QueueName, StreamName, JobStatus
from common.nats_queue import NatsQueue
from worker.base_worker import BaseWorker
from worker.config import Settings

logger = get_logger(__name__)


class StartWorker(BaseWorker):
    """Worker that processes transcription jobs from Redis queue."""

    def __init__(
            self,
            settings: Settings,
            nats_: NatsQueue,
            name: str = "start_worker"
    ):
        """Initialize transcriber worker.

        Args:
            settings: Settings object containing configuration
            nats_: NatsQueue object for NATS communication
            name: Name of the worker
        """
        # Initialize components once in constructor
        super().__init__(settings, nats_, name)

    def name(self) -> str:
        return "start_worker"

    def stream(self) -> StreamName:
        return StreamName.JOBS

    def queue(self) -> QueueName:
        return QueueName.START

    async def _process(self, job: TranscriptionJob) -> dict:
        """
        Process a transcription job.
        1. sends two parallel messages to transcriber and diarizator
        Args:
            job: TranscriptionJob object containing job details
        """
        logger.info("processing_job", job_id=job.id)
        await self._set_job_status(job.id, JobStatus.TR_TRANSCRIPTION, 15)

        await self.nats.publish(QueueName.DIARIZE, job.id)
        await self.nats.publish(QueueName.TRANSCRIBE, job.id)
        return {}
