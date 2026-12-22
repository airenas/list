"""Transcriber worker that processes transcription jobs from queue."""

import asyncio
import tempfile
from pathlib import Path

import av
import soundfile as sf
from common.logging_config import get_logger
from common.models import (
    AUDIO_16k_NAME,
    ErrorCode,
    JobStatus,
    QueueName,
    Results,
    StreamName,
    TranscriptionJob,
)
from common.nats_queue import NatsQueue
from common.worker.base_worker import BaseWorker
from common.worker.config import Settings

logger = get_logger(__name__)


class ConvertWorker(BaseWorker):
    """Worker that processes transcription jobs from Redis queue."""

    def stream(self) -> StreamName:
        return StreamName.JOBS

    def queue(self) -> QueueName:
        return QueueName.CONVERT

    def __init__(
        self, settings: Settings, nats_: NatsQueue, name: str = "convert-worker"
    ):
        """Initialize convert worker.

        Args:
            settings: Settings object containing configuration
            nats_: NatsQueue object for NATS communication
            name: Name of the worker
        """
        # Initialize components once in constructor
        super().__init__(settings, nats_, name)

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
        await self._set_job_status(job.id, JobStatus.TR_AUDIO_CONVERT, 20)

        async with self.nats.temp_audio(job.id, job.file) as audio_path:
            # file exists only inside this block
            return await self._convert(str(audio_path), job)

    async def _convert(self, file_path: str, job: TranscriptionJob) -> dict:
        """Run conversion in a separate thread."""
        job_id = job.id
        logger.info("converting_audio_file", job_id=job_id, file_path=file_path)
        with tempfile.TemporaryDirectory(prefix="audio-convert-") as tmp_dir:
            output_path = Path(tmp_dir) / AUDIO_16k_NAME
            await asyncio.to_thread(convert, file_path, str(output_path))

            duration = get_duration(str(output_path))
            await self.nats.save_result_file(
                str(duration), job.id, Results.DURATION_TXT
            )
            if duration < self.settings.worker.min_audio_length:
                await self._set_job_error(
                    job.id,
                    err_code=ErrorCode.TOO_SHORT_AUDIO,
                    e=f"Audio len {duration} < {self.settings.worker.min_audio_length}",
                )
                return {}
            if duration > self.settings.worker.max_audio_length:
                await self._set_job_error(
                    job.id,
                    err_code=ErrorCode.TOO_LONG_AUDIO,
                    e=f"Audio len {duration} > {self.settings.worker.max_audio_length}",
                )
                return {}

            with output_path.open("rb") as f:
                await self.nats.save_audio_file(f, job_id, AUDIO_16k_NAME)

        await self._set_job_status(job.id, JobStatus.TR_AUDIO_CONVERT, 25)
        await self.nats.publish(QueueName.DIARIZE, job.id)
        await self.nats.publish(QueueName.TRANSCRIBE, job.id)
        return {}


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


def get_duration(file_path):
    """Get duration of audio file in seconds."""
    try:
        with sf.SoundFile(file_path) as f:
            return len(f) / f.samplerate
    except Exception as e:
        logger.error("error_getting_duration", file_path=file_path, error=str(e))
        return None
