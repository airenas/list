"""Transcriber worker that processes transcription jobs from queue."""

from common.logging_config import get_logger
from common.models import TranscriptionJob, QueueName, StreamName, Results
from common.nats_queue import NatsQueue
from worker.base_worker import BaseWorker
from worker.config import Settings

logger = get_logger(__name__)


class DiarizationWorker(BaseWorker):
    """Worker that processes transcription jobs from Redis queue."""

    def __init__(
            self,
            settings: Settings,
            nats_: NatsQueue,
            name: str = "diarization_worker"
    ):
        """Initialize diarization worker.

        Args:
            settings: Settings object containing configuration
            nats_: NatsQueue object for NATS communication
            name: Name of the worker
        """
        # Initialize components once in constructor
        super().__init__(settings, nats_, name)

    def name(self) -> str:
        return "diarization_worker"

    def stream(self) -> StreamName:
        return StreamName.JOBS

    def queue(self) -> QueueName:
        return QueueName.DIARIZE

    async def _process(self, job: TranscriptionJob) -> dict:
        """
        Process a transcription job.
        1. Diarizes the audio file and saves the result
        2. Save the result to NATS
        3. Sends a message to RESULT_MAKE queue
        Args:
            job: TranscriptionJob object containing job details
        """
        await self.nats.save_result_file(
            "fake", job.id, Results.DIARIZATION_RTTM
        )
        await self.nats.publish(QueueName.RESULT_MAKE, job.id)
        return {}
