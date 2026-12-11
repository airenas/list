"""Transcriber worker that processes transcription jobs from queue."""
from pathlib import Path

import av
import soundfile as sf
from zipformer_lt.asr import Transcription

from common.exceptions import JobProcessingError
from common.file_handler import FileHandler
from common.job_queue import JobManager
from common.logging_config import get_logger
from common.models import JobStatus, Results, ErrorCode
from worker.base_worker import BaseWorker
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


def convert(src: str, dst: str, sr: int = 16000, codec: str = "pcm_s16le",
            layout: str = "mono", bit_rate: int | None = None) -> None:
    with av.open(src) as inp, av.open(dst, "w") as out:  # output format comes from the extension
        out_stream = out.add_stream(codec, rate=sr, layout=layout)
        if bit_rate:
            out_stream.bit_rate = bit_rate

        # the resampler converts to exactly what the encoder wants
        resampler = av.AudioResampler(
            format=out_stream.format.name,
            layout=layout,
            rate=sr,
            frame_size=out_stream.frame_size or 0,  # lossy codecs need fixed frame sizes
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


class TranscriberWorker(BaseWorker):
    """Worker that processes transcription jobs from Redis queue."""

    def __init__(self, settings: Settings, name: str = "transcribe-wrk", queue_name: str = "transcribe"):
        """Initialize transcriber worker.

        Args:
            settings: Settings object containing configuration
            queue_name: Name of the queue to listen to
        """
        # Initialize components once in constructor
        self.job_manager = JobManager(settings.redis, settings.job)
        self.file_handler = FileHandler(settings.upload_dir, settings.job)
        self.transcriber = ZipformerSSLTranscriber(settings.worker.model_path)

        # Pass the process method and settings to base worker
        super().__init__(settings, name, queue_name, self._process_job)

    def _process_job(self, job_id: str) -> dict:
        """Process a transcription job from the queue.

        This method is called by RQ workers. It:
        1. Gets the job details from Redis
        2. Loads the audio file
        3. Runs transcription
        4. Saves results
        5. Updates job status

        Args:
            job_id: Job ID to process

        Returns:
            Dictionary with result information

        Raises:
            Exception: If processing fails (will be caught by RQ)
        """
        logger.info("processing_transcription_job", job_id=job_id)

        try:
            # Get job details
            job = self.job_manager.get_job(job_id)
            if not job:
                raise JobProcessingError(job_id, "Job not found in Redis")

            # Update status to WORKING
            job.status = JobStatus.TR_TRANSCRIPTION
            job.progress = 40
            job.error = None
            job.error_code = None
            job.available_results = []
            self.job_manager.update_job(job)
            self.job_manager.publish_job_update(job_id, job)
            logger.info("job_status_updated", job_id=job_id, status=job.status.value)

            # Get audio file path
            file_path = job.file_path
            ext = Path(file_path).suffix.lower()
            if ext not in [".wav", ".mp3"]:
                wanted = file_path + ".wav"
                logger.info("converting_audio_file", job_id=job_id, from_ext=ext, to_ext=".wav")
                convert(file_path, wanted)
                file_path = wanted

            job.progress = 50
            self.job_manager.update_job(job)
            self.job_manager.publish_job_update(job_id, job)

            logger.info("loading_audio_file", job_id=job_id, file_path=file_path)

            # Perform transcription
            logger.info("starting_transcription", job_id=job_id)
            result: Transcription = self.transcriber.transcribe(file_path)
            logger.info("transcription_completed", job_id=job_id)

            job.status = JobStatus.TR_RESULT_MAKE
            job.progress = 90
            self.job_manager.update_job(job)
            self.job_manager.publish_job_update(job_id, job)
            logger.info("job_status_updated", job_id=job_id, status=job.status.value)

            # Update progress and result
            job.status = JobStatus.COMPLETED
            job.result = result.get("text")
            duration = get_duration(file_path)
            job.lattice_result = make_lattice(result, duration)
            job.available_results = [Results.RESULT_FINAL_TXT.value, Results.LATTICE_RESULT.value]
            job.progress = 100
            job.error = None
            job.error_code = None
            self.job_manager.update_job(job)
            self.job_manager.publish_job_update(job_id, job)

            logger.info(
                "job_completed",
                job_id=job_id,
                result_length=len(result) if result else 0,
            )

            return {
                "job_id": job_id,
                "status": "completed",
                "result": result,
            }

        except JobProcessingError as e:
            logger.error("job_processing_error", job_id=job_id, error=str(e))
            try:
                job = self.job_manager.get_job(job_id)
                if job:
                    job.status = JobStatus.SERVICE_ERROR
                    job.error = str(e)
                    job.error_code = ErrorCode.SERVICE_ERROR
                    self.job_manager.update_job(job)
                    self.job_manager.publish_job_update(job_id, job)
            except Exception as update_error:
                logger.error(
                    "failed_to_update_job_status",
                    job_id=job_id,
                    error=str(update_error),
                )
            raise

        except Exception as e:
            logger.error(
                "unexpected_error_during_transcription",
                job_id=job_id,
                error=str(e),
                exc_info=True,
            )
            try:
                job = self.job_manager.get_job(job_id)
                if job:
                    job.status = JobStatus.SERVICE_ERROR
                    job.error = str(e)
                    job.error_code = ErrorCode.SERVICE_ERROR
                    self.job_manager.update_job(job)
                    self.job_manager.publish_job_update(job_id, job)
            except Exception as update_error:
                logger.error(
                    "failed_to_update_job_status",
                    job_id=job_id,
                    error=str(update_error),
                )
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
