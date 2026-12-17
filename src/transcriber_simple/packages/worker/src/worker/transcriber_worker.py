"""Transcriber worker that processes transcription jobs from queue."""

import asyncio
import json
from pathlib import Path

import av
import soundfile as sf

from common.exceptions import JobProcessingError
from common.logging_config import get_logger
from common.models import JobStatus, QueueName, Results, StreamName, TranscriptionJob
from common.nats_queue import NatsQueue
from worker.base_worker import BaseWorker
from worker.config import Settings
from worker.transcription.transcriber import ZipformerSSLTranscriber

logger = get_logger(__name__)


class TranscriberWorker(BaseWorker):
    """Worker that processes transcription jobs from Redis queue."""

    def stream(self) -> StreamName:
        return StreamName.JOBS

    def queue(self) -> QueueName:
        return QueueName.TRANSCRIBE

    def __init__(
            self,
            settings: Settings,
            nats_: NatsQueue,
            name: str = "transcriber-worker"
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
        await self._set_job_status(job.id, JobStatus.TR_RESULT_MAKE, 20)

        async with self.nats.temp_audio(job.id, job.file) as audio_path:
            # file exists only inside this block
            await self._set_job_status(job.id, JobStatus.TR_TRANSCRIPTION, 30)
            await self._transcribe(str(audio_path), job)
        logger.info("transcription_job_completed", job_id=job.id)
        return {"id": job.id}

    async def _transcribe(self, file_path: str, job: TranscriptionJob) -> dict:
        """Run transcription in a separate thread."""
        job_id = job.id
        try:
            logger.info("transcribing_audio_file", job_id=job_id, file_path=file_path)
            # Get audio file path
            ext = Path(file_path).suffix.lower()
            if ext not in [".wav", ".mp3"]:
                wanted = file_path + ".wav"
                logger.info(
                    "converting_audio_file", job_id=job.id, from_ext=ext, to_ext=".wav"
                )
                await asyncio.to_thread(convert, file_path, wanted)
                file_path = wanted

            await self._set_job_status(job.id, JobStatus.TR_TRANSCRIPTION, 50)
            logger.info("loading_audio_file", job_id=job_id, file_path=file_path)

            # Perform transcription
            logger.info("starting_transcription", job_id=job_id)
            result = await asyncio.to_thread(self.transcriber.transcribe, file_path)
            await self._set_job_status(job.id, JobStatus.TR_TRANSCRIPTION, 80)
            await self._set_job_status(job.id, JobStatus.TR_RESULT_MAKE, 90)

            duration = get_duration(file_path)

            await self.nats.save_result_file(
                json.dumps(result), job_id, Results.TRANSCRIPTION_JSON
            )
            await self.nats.save_result_file(
                str(duration), job_id, Results.DURATION_TXT
            )

            await self.nats.publish(QueueName.RESULT_MAKE, job.id)

            return {
                "job_id": job_id,
            }

        except JobProcessingError as e:
            await self._set_job_error(job_id, e)
            raise
        except Exception as e:
            await self._set_job_error(job_id, e)
            raise JobProcessingError(job_id, str(e))


def get_duration(file_path):
    """Get duration of audio file in seconds."""
    try:
        with sf.SoundFile(file_path) as f:
            return len(f) / f.samplerate
    except Exception as e:
        logger.error("error_getting_duration", file_path=file_path, error=str(e))
        return None


def convert(
        src: str,
        dst: str,
        sr: int = 16000,
        codec: str = "pcm_s16le",
        layout: str = "mono",
        bit_rate: int | None = None,
) -> None:
    with av.open(src) as inp, av.open(
            dst, "w"
    ) as out:  # output format comes from the extension
        out_stream = out.add_stream(codec, rate=sr, layout=layout)
        if bit_rate:
            out_stream.bit_rate = bit_rate

        # the resampler converts to exactly what the encoder wants
        resampler = av.AudioResampler(
            format=out_stream.format.name,
            layout=layout,
            rate=sr,
            frame_size=out_stream.frame_size
                       or 0,  # lossy codecs need fixed frame sizes
        )

        def encode(frames):
            for f in frames:
                for packet_ in out_stream.encode(f):
                    out.mux(packet_)

        for frame in inp.decode(audio=0):
            frame.pts = None  # let the resampler/encoder assign timestamps
            encode(resampler.resample(frame))
        encode(resampler.resample(None))  # flush the resampler
        for packet_ in out_stream.encode(None):  # flush the encoder
            out.mux(packet_)
