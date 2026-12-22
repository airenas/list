"""Transcriber worker that processes transcription jobs from queue."""

import asyncio
import io

import soundfile as sf
import torch
from common.logging_config import get_logger
from common.models import (
    AUDIO_16k_NAME,
    ParamNames,
    QueueName,
    Results,
    StreamName,
    TranscriptionJob,
    JobStatus,
)
from common.nats_queue import NatsQueue
from common.worker.base_worker import BaseWorker
from pyannote.audio import Pipeline

from worker_dia.config import Settings

# import torchaudio

logger = get_logger(__name__)

torch.backends.cuda.matmul.allow_tf32 = True
torch.backends.cudnn.allow_tf32 = True


def extract_speakers_from_job(job: TranscriptionJob) -> int | None:
    res = job.params.get(ParamNames.NUMBER_OF_SPEAKERS.value)
    if res is None:
        return None
    try:
        return int(res)
    except ValueError:
        logger.warning(
            "Invalid number of speakers in job params", job_id=job.id, value=res
        )
        return None


def annotation_to_rttm(annotation) -> str:
    buf = io.StringIO()
    annotation.write_rttm(buf)
    return buf.getvalue()


class DiarizationWorker(BaseWorker):
    """Worker that processes transcription jobs from Redis queue."""

    def __init__(
        self, settings: Settings, nats_: NatsQueue, name: str = "diarization_worker"
    ):
        """Initialize diarization worker.

        Args:
            settings: Settings object containing configuration
            nats_: NatsQueue object for NATS communication
            name: Name of the worker
        """
        # Initialize components once in constructor
        self.settings = settings
        self.pipeline: Pipeline | None = None
        super().__init__(settings, nats_, name)

    async def initialize(self):
        """Load the transcription model."""
        self.logger.info(
            "loading_transcription_model",
            model_path=self.settings.diarization_model_path,
        )
        self.pipeline = Pipeline.from_pretrained(
            f"{self.settings.diarization_model_path}/config.yaml"
        )

        if self.settings.diarization_device != "cpu":
            self.pipeline.to(torch.device(self.settings.diarization_device))

        self.logger.info("diarization_model_loaded")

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
        async with self.nats.temp_audio(job.id, AUDIO_16k_NAME) as audio_path:
            number_of_speakers = extract_speakers_from_job(job)
            logger.info(
                "number_of_speakers",
                job_id=job.id,
                number_of_speakers=number_of_speakers,
            )
            await self._set_job_status(
                job.id, status=JobStatus.TR_DIARIZATION, progress=None
            )
            res = await asyncio.to_thread(self._diarize, audio_path, number_of_speakers)

        await self.nats.save_result_file(res, job.id, Results.DIARIZATION_RTTM)
        await self.nats.publish(QueueName.RESULT_MAKE, job.id)
        return {}

    def _diarize(self, audio_path: str, number_of_speakers: int | None):
        """Diarizes the audio file and saves the result.

        Args:
            audio_path: Path to the audio file
            number_of_speakers: Number of speakers in the audio file
        """
        # waveform, sample_rate = torchaudio.load(audio_path)
        data, sample_rate = sf.read(
            audio_path, dtype="float32", always_2d=True
        )  # (time, channels)
        waveform = torch.from_numpy(data.T.copy())

        if self.pipeline is None:
            raise RuntimeError("Diarization pipeline is not initialized")
        output = self.pipeline(
            {"waveform": waveform, "sample_rate": sample_rate},
            num_speakers=number_of_speakers,
        )
        res = output.exclusive_speaker_diarization
        return annotation_to_rttm(res)
