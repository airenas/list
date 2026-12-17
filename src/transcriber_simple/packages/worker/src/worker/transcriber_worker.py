"""Transcriber worker that processes transcription jobs from queue."""

import asyncio
from pathlib import Path

import av
import nats.errors
import soundfile as sf
from common.exceptions import JobProcessingError
from common.logging_config import LoggerMixin, get_logger
from common.models import JobStatus, QueueName, Results, StreamName, TranscriptionJob
from common.nats_queue import ACK_WAIT, NatsQueue
from zipformer_lt.asr import Transcription

from worker.config import Settings
from worker.transcriber import ZipformerSSLTranscriber

logger = get_logger(__name__)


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


class TranscriberWorker(LoggerMixin):
    """Worker that processes transcription jobs from Redis queue."""

    def __init__(
        self,
        settings: Settings,
        nats_: NatsQueue,
    ):
        """Initialize transcriber worker.

        Args:
            settings: Settings object containing configuration
            queue_name: Name of the queue to listen to
        """
        # Initialize components once in constructor
        self.settings = settings
        self.nats = nats_
        self.transcriber: ZipformerSSLTranscriber | None = None
        self.name = "transcriber-worker"

    async def load_models(self):
        """Load the transcription model."""
        self.logger.info(
            "loading_transcription_model", model_path=self.settings.worker.model_path
        )
        self.transcriber = ZipformerSSLTranscriber(self.settings.worker.model_path)
        self.logger.info("transcription_model_loaded")

    async def run(self, stop: asyncio.Event) -> None:
        """Fetch one job at a time until `stop` is set."""
        sub = await self.nats.pull_subscribe(
            stream=StreamName.JOBS, queue=QueueName.START, durable=self.name
        )
        self.logger.info("transcriber_started", durable=self.name)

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

        self.logger.info("transcriber_stopped")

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
        logger.info("processing_transcription_job", job_id=job.id)

        logger.info("processing_transcription_job", job_id=job.id)

        await self._set_job_status(job.id, JobStatus.TR_TRANSCRIPTION, 20)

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
            logger.info("transcription_completed", job_id=job_id)
            await self._set_job_status(job.id, JobStatus.TR_RESULT_MAKE, 90)

            # Update progress and result
            text = result.get("text")
            duration = get_duration(file_path)
            lattice_result = make_lattice(result, duration)

            await self.nats.save_result_file(
                text, job_id, Results.RESULT_FINAL_TXT.value
            )
            await self.nats.save_result_file(
                lattice_result, job_id, Results.LATTICE_RESULT.value
            )

            job = await self.nats.get_job(job_id)  # refresh job from NATS
            job.status = JobStatus.COMPLETED
            job.text = text[:500] if text else None
            job.progress = 100
            job.available_results = [
                Results.RESULT_FINAL_TXT.value,
                Results.LATTICE_RESULT.value,
            ]
            await self.nats.update_job(job)
            logger.info(
                "job_completed",
                job_id=job_id,
                result_length=len(result) if result else 0,
            )
            return {
                "job_id": job_id,
            }

        except JobProcessingError as e:
            await self._set_job_error(job_id, e)
            raise
        except Exception as e:
            await self._set_job_error(job_id, e)
            raise JobProcessingError(job_id, str(e))


def make_lattice(data: Transcription, duration: float | None) -> str:
    """
        Convert transcription data to lattice format.
        Args:
            data: Transcription data containing tokens and timestamps
            duration: Duration of the audio file in seconds

        Returns:
            Lattice formatted string

    # 1 S0000
    1 0 0.6 piktžolės
    1 0.6 0.76 ir
    1 0.76 1.4 nesėtos
    1 1.4 1.8 auga
    """

    def fmt(x: float) -> str:
        return f"{round(x, 2):g}"

    tokens, stamps = data.get("tokens"), data.get("timestamps")
    speaker = "S0000"
    lines = [f"# 1 {speaker}"]
    if tokens is None or stamps is None:
        return "\n".join(lines) + "\n"

    words = []  # [text, start]
    for tok, ts in zip(tokens, stamps):
        if tok.startswith(" ") or not words:
            words.append([tok.strip(), ts])
        else:
            words[-1][0] += tok

    last_end = duration if duration is not None else stamps[-1] + 0.5
    lines = [f"# 1 {speaker}"]
    for i, (w, start) in enumerate(words):
        end = words[i + 1][1] if i + 1 < len(words) else last_end
        lines.append(f"1 {fmt(start)} {fmt(end)} {w}")
    return "\n".join(lines) + "\n"
