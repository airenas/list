"""Transcriber worker that processes transcription jobs from queue."""

import asyncio
import json

import soundfile as sf
import torch
from common.logging_config import get_logger
from common.models import (
    AUDIO_16k_NAME,
    JobStatus,
    QueueName,
    Results,
    StreamName,
    TranscriptionJob,
)
from common.nats_queue import NatsQueue
from common.worker.base_worker import BaseWorker
from common.worker.config import Settings

from worker.transcription.transcriber import ZipformerSSLTranscriber

logger = get_logger(__name__)


class TranscriberWorker(BaseWorker):
    """Worker that processes transcription jobs from Redis queue."""

    def stream(self) -> StreamName:
        return StreamName.JOBS

    def queue(self) -> QueueName:
        return QueueName.TRANSCRIBE

    def __init__(
        self, settings: Settings, nats_: NatsQueue, name: str = "transcriber-worker"
    ):
        """Initialize transcriber worker.

        Args:
            settings: Settings object containing configuration
            nats_: NatsQueue object for NATS communication
            name: Name of the worker
        """
        # Initialize components once in constructor
        self.transcriber: ZipformerSSLTranscriber | None = None
        super().__init__(settings, nats_, name)

    async def initialize(self):
        """Load the transcription model."""
        self.logger.info(
            "loading_transcription_model", model_path=self.settings.worker.model_path
        )
        self.transcriber = ZipformerSSLTranscriber(self.settings.worker.model_path)

        self.logger.info("cuda", available=torch.cuda.is_available())
        for name in ("model", "_model", "net"):  # guess the attribute name
            m = getattr(self.transcriber.asr, name, None)
            if isinstance(m, torch.nn.Module):
                self.logger.info(
                    "asr_device", attr=name, device=str(next(m.parameters()).device)
                )
                break

        self.logger.info("transcription_model_loaded")

    async def _process(self, job: TranscriptionJob) -> dict:
        """Process a transcription job from the queue.

        1. Gets the job file from Nats
        3. Runs transcription
        4. Saves results
        5. Updates job status

        Args:
            job: Job to process

        Returns:
            Dictionary with result information

        Raises:
            Exception: If processing fails (will be caught by RQ)
        """
        await self._set_job_status(job.id, JobStatus.TR_RESULT_MAKE, 30)

        async with self.nats.temp_audio(job.id, AUDIO_16k_NAME) as audio_path:
            # file exists only inside this block
            await self._set_job_status(job.id, JobStatus.TR_TRANSCRIPTION, 35)
            await self._transcribe(str(audio_path), job)
        logger.info("transcription_job_completed", job_id=job.id)
        return {"id": job.id}

    async def _transcribe(self, file_path: str, job: TranscriptionJob) -> dict:
        """Run transcription in a separate thread."""
        logger.info("transcribing_audio_file", job_id=job.id, file_path=file_path)
        # Get audio file path
        # Perform transcription
        logger.info("starting_transcription", job_id=job.id)
        result = await asyncio.to_thread(self.transcriber.transcribe, file_path)
        await self._set_job_status(job.id, JobStatus.TR_TRANSCRIPTION, 70)

        duration = get_duration(file_path)

        await self.nats.save_result_file(
            json.dumps(result), job.id, Results.TRANSCRIPTION_JSON
        )
        await self.nats.save_result_file(str(duration), job.id, Results.DURATION_TXT)

        await self.nats.publish(QueueName.RESULT_MAKE, job.id)

        return {}


def get_duration(file_path):
    """Get duration of audio file in seconds."""
    try:
        with sf.SoundFile(file_path) as f:
            return len(f) / f.samplerate
    except Exception as e:
        logger.error("error_getting_duration", file_path=file_path, error=str(e))
        return None
