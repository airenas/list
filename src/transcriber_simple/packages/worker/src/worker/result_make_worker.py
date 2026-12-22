"""Transcriber worker that processes transcription jobs from queue."""

import json
from dataclasses import dataclass

import httpx
from common.exceptions import JobProcessingError
from common.logging_config import get_logger
from common.models import (
    JobStatus,
    KVKeys,
    QueueName,
    Results,
    StreamName,
    TranscriptionJob,
)
from common.nats_queue import NatsQueue
from common.worker.base_worker import BaseWorker
from common.worker.config import Settings
from nats.js.errors import KeyWrongLastSequenceError
from zipformer_lt.asr import Transcription

from worker.number_normalizer import NormalizationResult, NumberNormalizer

logger = get_logger(__name__)


@dataclass(frozen=True)
class SpeakerWord:
    word: str
    start: float
    end: float
    speaker: str  # "S0000", "S0001", ...


@dataclass(frozen=True)
class Speakers:
    speaker: str  # "S0000", "S0001", ...
    words: list[SpeakerWord]


def add_numbers_to_speakers(
    speakers: list[Speakers], norm_result: list[NormalizationResult]
) -> list[Speakers]:
    if len(speakers) != len(norm_result):
        raise ValueError(
            f"Speakers and normalization results length mismatch: {len(speakers)} vs {len(norm_result)}"
        )
    res = []
    for i, (speaker, norm) in enumerate(zip(speakers, norm_result)):
        words = {i: word for i, word in enumerate(speaker.words)}
        res_words = []
        for span in norm.spans:
            from_ = span.start
            to_ = span.end
            if from_ < 0 or to_ >= len(speaker.words):
                raise ValueError(
                    f"Normalization span out of bounds for speaker {speaker.speaker}: {from_}-{to_} vs {len(speaker.words)}"
                )
            wf = words[from_]
            we = words[to_]
            res_words.append(SpeakerWord(span.text, wf.start, we.end, speaker.speaker))
        res.append(Speakers(speaker.speaker, res_words))
    return res


def prepare_number_normalize_inputs(speakers: list[Speakers]) -> list[str]:
    res = []
    for sp in speakers:
        res.append(" ".join(w.word for w in sp.words))
    return res


def make_text(speakers: list[Speakers]) -> str:
    """Make text from speakers."""
    lines = []
    for sp in speakers:
        lines.append(" ".join(w.word for w in sp.words))
    return "\n".join(lines).strip()


class ResultMakeWorker(BaseWorker):
    """Worker that processes transcription jobs from Redis queue."""

    def stream(self) -> StreamName:
        return StreamName.JOBS

    def queue(self) -> QueueName:
        return QueueName.RESULT_MAKE

    def __init__(
        self, settings: Settings, nats_: NatsQueue, name: str = "result-make-worker"
    ):
        """Initialize transcriber worker.

        Args:
            settings: Settings object containing configuration
            nats_: NatsQueue object for NATS communication
            name: Name of the worker
        """
        # Initialize components once in constructor
        self.normalizer = NumberNormalizer(settings.worker.invnorm_url)
        super().__init__(settings, nats_, name)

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
            self.logger.info(
                "got msg, but missing some results, waiting for the next msg.",
                job_id=job.id,
                have=have,
                expected=parts,
            )
            return {}

        # Both messages can arrive at the same time and both see "complete".
        # An atomic creation makes sure only one of them does the merge.
        ready_key = f"{job.id}/{KVKeys.RESULT_READY.value}"
        try:
            ready_revision = await self.nats.jobs_kv.create(ready_key, b"1")
        except KeyWrongLastSequenceError:  # key already exists
            return {}

        if job.status == JobStatus.COMPLETED:
            return {}

        completed = False
        try:
            await self._set_job_status(job.id, JobStatus.TR_RESULT_MAKE, 90)
            transcript_str = await self.nats.get_txt(job.id, Results.TRANSCRIPTION_JSON)
            result = json.loads(transcript_str) if transcript_str else {}

            speakers_str = await self.nats.get_txt(job.id, Results.DIARIZATION_RTTM)

            duration_str = await self.nats.get_txt(job.id, Results.DURATION_TXT)
            duration = float(duration_str) if duration_str else None

            speakers = make_speaker_words(result, duration, speakers_str)

            texts = prepare_number_normalize_inputs(speakers)
            async with httpx.AsyncClient(timeout=20.0) as client:
                norm_result = await self.normalizer.normalize(
                    client,
                    texts=texts,
                )
            speakers = add_numbers_to_speakers(speakers, norm_result)

            text = make_text(speakers)
            lattice_result = make_lattice(speakers)

            await self.nats.save_result_file(text, job.id, Results.RESULT_FINAL_TXT)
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
            completed = True
            return {}

        except JobProcessingError:
            raise
        except Exception as e:
            raise JobProcessingError(job.id, str(e)) from e
        finally:
            if not completed:
                await self.nats.jobs_kv.delete(ready_key, last=ready_revision)


def parse_rttm(text: str) -> list[tuple[float, float, str]]:
    """Return sorted (start, end, speaker) segments."""
    segs = []
    for line in text.splitlines():
        p = line.split()
        if len(p) < 8 or p[0] != "SPEAKER":
            continue
        start, dur = float(p[3]), float(p[4])
        segs.append((start, start + dur, p[7]))
    segs.sort()
    return segs


def split_into_speakers(result: list[SpeakerWord]) -> list[Speakers]:
    """Split words into speakers."""
    if not result:
        return []
    speakers = []
    current_speaker = result[0].speaker
    current_words = []
    for w in result:
        if w.speaker != current_speaker:
            speakers.append(Speakers(current_speaker, current_words))
            current_speaker = w.speaker
            current_words = []
        current_words.append(w)
    speakers.append(Speakers(current_speaker, current_words))
    return speakers


def make_speaker_words(
    data: Transcription,
    duration: float | None,
    rttm: str | None,
) -> list[Speakers]:
    tokens, stamps = data.get("tokens"), data.get("timestamps")
    if not tokens or not stamps:
        return []

    # tokens -> words: a token starting with a space begins a new word
    words: list[list] = []  # [text, start]
    for tok, ts in zip(tokens, stamps):
        if tok.startswith(" ") or not words:
            words.append([tok.strip(), ts])
        else:
            words[-1][0] += tok

    last_end = duration if duration is not None else stamps[-1] + 0.5
    segs = parse_rttm(rttm) if rttm else []

    names: dict[str, str] = {}  # RTTM label -> S0000, S0001 (by first appearance)

    def name(label: str | None) -> str:
        if label is None:
            return "S0000"
        if label not in names:
            names[label] = f"S{len(names):04d}"
        return names[label]

    result = []
    for i, (w, start) in enumerate(words):
        end = words[i + 1][1] if i + 1 < len(words) else last_end
        result.append(SpeakerWord(w, start, end, name(pick_speaker(segs, start, end))))

    return split_into_speakers(result)


def pick_speaker(segs, start: float, end: float) -> str | None:
    """Speaker with the largest overlap; fall back to the nearest segment."""
    if not segs:
        return None
    best, best_ov = None, 0.0
    for s, e, spk in segs:
        ov = min(end, e) - max(start, s)
        if ov > best_ov:
            best, best_ov = spk, ov
    if best is not None:
        return best
    mid = (start + end) / 2
    return min(
        segs,
        key=lambda x: (
            0 if x[0] <= mid <= x[1] else min(abs(mid - x[0]), abs(mid - x[1]))
        ),
    )[2]


def make_lattice(speakers: list[Speakers]) -> str:
    def fmt(x: float) -> str:
        return f"{round(x, 2):g}"

    if not speakers:
        return "# 1 S0000\n"
    lines = []
    for sp in speakers:
        lines.append(f"# 1 {sp.speaker}")
        for w in sp.words:
            lines.append(f"1 {fmt(w.start)} {fmt(w.end)} {w.word.replace(' ', '_')}")
    return "\n".join(lines) + "\n"
