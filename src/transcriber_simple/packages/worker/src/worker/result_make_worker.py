"""Transcriber worker that processes transcription jobs from queue."""

import json

from nats.js.errors import KeyWrongLastSequenceError
from zipformer_lt.asr import Transcription

from common.exceptions import JobProcessingError
from common.logging_config import get_logger
from common.models import JobStatus, QueueName, Results, StreamName, TranscriptionJob
from common.nats_queue import NatsQueue
from common.worker.base_worker import BaseWorker
from common.worker.config import Settings

logger = get_logger(__name__)


class ResultMakeWorker(BaseWorker):
    """Worker that processes transcription jobs from Redis queue."""

    def stream(self) -> StreamName:
        return StreamName.JOBS

    def queue(self) -> QueueName:
        return QueueName.RESULT_MAKE

    def __init__(
            self,
            settings: Settings,
            nats_: NatsQueue,
            name: str = "result-make-worker"
    ):
        """Initialize transcriber worker.

        Args:
            settings: Settings object containing configuration
            nats_: NatsQueue object for NATS communication
            name: Name of the worker
        """
        # Initialize components once in constructor
        super().__init__(settings, nats_, name)

    async def initialize(self):
        pass

    async def _process(self, job: TranscriptionJob) -> dict:
        """Process a transcription job from the queue.

        1. Gets the transcription results file from Nats
        2. merges the results and saves them to Nats
        3. Updates job status

        Args:
            job: Job to process

        Returns:
            Dictionary with result information

        Raises:
            Exception: If processing fails (will be caught by RQ)
        """

        self.logger.info("processing_transcription_job", job_id=job.id)
        parts = {Results.TRANSCRIPTION_JSON, Results.DIARIZATION_RTTM}
        have = {p for p in parts if await self.nats.result_exists(job.id, p)}
        if len(have) != len(parts):
            self.logger.info("got msg, but missing some results, waiting for the next msg.", job_id=job.id, have=have, expected=parts)
            return {}

        # Both messages can arrive at the same time and both see "complete".
        # An atomic creation makes sure only one of them does the merge.
        try:
            await self.nats.jobs_kv.create(f"joined.{job.id}", b"1")
        except KeyWrongLastSequenceError:  # key already exists
            return {}

        await self._set_job_status(job.id, JobStatus.TR_RESULT_MAKE, 90)

        try:

            transcript_str = await self.nats.get_txt(job.id, Results.TRANSCRIPTION_JSON)
            result = json.loads(transcript_str) if transcript_str else {}

            speakers_str = await self.nats.get_txt(job.id, Results.DIARIZATION_RTTM)

            duration_str = await self.nats.get_txt(job.id, Results.DURATION_TXT)
            duration = float(duration_str) if duration_str else None

            lattice_result = make_lattice(result, duration)

            text = result.get("text", "")

            await self.nats.save_result_file(
                text, job.id, Results.RESULT_FINAL_TXT
            )
            await self.nats.save_result_file(
                lattice_result, job.id, Results.LATTICE_RESULT
            )

            job = await self.nats.get_job(job.id)  # refresh job from NATS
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
                job_id=job.id,
                result_length=len(text) if text else 0,
            )
            return {
                "job_id": job.id,
            }

        except JobProcessingError as e:
            await self._set_job_error(job.id, e)
            raise
        except Exception as e:
            await self._set_job_error(job.id, e)
            raise JobProcessingError(job.id, str(e))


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
