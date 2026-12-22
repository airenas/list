"""Tests for temporary conversion output."""

import asyncio
import threading
import wave
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from common.models import (
    AUDIO_16k_NAME,
    ErrorCode,
    JobStatus,
    QueueName,
    TranscriptionJob,
)
from common.nats_queue import NatsQueue
from common.worker.config import Settings, WorkerSettings
from worker.convert_worker import ConvertWorker


def write_audio(path: str) -> None:
    with wave.open(path, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16000)
        audio.writeframes(b"\0\0" * 16000)


@pytest.mark.parametrize(
    "outcome", ["success", "too_short", "conversion_error", "upload_error"]
)
async def test_conversion_removes_temporary_output(
    monkeypatch: pytest.MonkeyPatch, outcome: str
):
    outputs: list[Path] = []
    queue = AsyncMock(spec=NatsQueue)
    worker = ConvertWorker(
        Settings(
            worker=WorkerSettings(min_audio_length=2 if outcome == "too_short" else 0.1)
        ),
        queue,
    )
    job = TranscriptionJob(id="job", status=JobStatus.UPLOADED)

    def fake_convert(src: str, dst: str) -> None:
        outputs.append(Path(dst))
        write_audio(dst)
        if outcome == "conversion_error":
            raise RuntimeError("conversion failed")

    async def save_audio(file, job_id, filename):
        assert file.read()
        assert job_id == job.id
        assert filename == AUDIO_16k_NAME
        if outcome == "upload_error":
            raise RuntimeError("upload failed")

    monkeypatch.setattr("worker.convert_worker.convert", fake_convert)
    queue.save_audio_file.side_effect = save_audio

    if outcome in {"conversion_error", "upload_error"}:
        with pytest.raises(RuntimeError, match="failed"):
            await worker._convert("input.wav", job)
    else:
        await worker._convert("input.wav", job)

    assert len(outputs) == 1
    assert not outputs[0].exists()
    assert not outputs[0].parent.exists()
    if outcome == "success":
        queue.save_audio_file.assert_awaited_once()
        assert queue.publish.await_count == 2
        queue.publish.assert_any_await(QueueName.DIARIZE, job.id)
        queue.publish.assert_any_await(QueueName.TRANSCRIBE, job.id)
    elif outcome == "too_short":
        queue.save_audio_file.assert_not_awaited()
        queue.set_job_error.assert_awaited_once_with(
            job.id, ErrorCode.TOO_SHORT_AUDIO, "Audio len 1.0 < 2.0"
        )


async def test_concurrent_conversions_use_distinct_files(
    monkeypatch: pytest.MonkeyPatch,
):
    outputs: list[Path] = []
    barrier = threading.Barrier(2, timeout=5)
    queue = AsyncMock(spec=NatsQueue)
    worker = ConvertWorker(Settings(), queue)

    def fake_convert(src: str, dst: str) -> None:
        outputs.append(Path(dst))
        barrier.wait()
        write_audio(dst)

    async def save_audio(file, job_id, filename):
        assert file.read()

    monkeypatch.setattr("worker.convert_worker.convert", fake_convert)
    queue.save_audio_file.side_effect = save_audio
    await asyncio.gather(
        worker._convert(
            "first.wav", TranscriptionJob(id="first", status=JobStatus.UPLOADED)
        ),
        worker._convert(
            "second.wav", TranscriptionJob(id="second", status=JobStatus.UPLOADED)
        ),
    )

    assert len(outputs) == 2
    assert outputs[0] != outputs[1]
    assert all(not path.parent.exists() for path in outputs)
