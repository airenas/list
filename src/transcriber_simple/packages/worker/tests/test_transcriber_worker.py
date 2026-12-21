"""Transcription retry behavior with real NATS messages."""

import asyncio
import io
import json
import wave

import pytest
from common.models import (
    AUDIO_16k_NAME,
    ErrorCode,
    JobStatus,
    QueueName,
    Results,
    StreamName,
)
from common.nats_queue import NatsQueue
from common.worker.config import Settings, WorkerSettings
from worker.transcriber_worker import TranscriberWorker


@pytest.mark.parametrize("failures", [1, 2])
async def test_transcription_retries_and_reports_failure(
    queue: NatsQueue, monkeypatch: pytest.MonkeyPatch, failures: int
):
    audio = io.BytesIO()
    with wave.open(audio, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(b"\0\0" * 16000)
    audio.seek(0)
    await queue.save_audio_file(audio, "retry-job", AUDIO_16k_NAME)
    await queue.start_job("retry-job", "audio.wav", {})
    await queue.publish(QueueName.TRANSCRIBE, "retry-job")

    calls = []

    def initialize_model(self, model_path):
        self.asr = None

    def transcribe(self, file_path):
        calls.append(file_path)
        if len(calls) <= failures:
            raise RuntimeError("transcription failed")
        return {"text": "recognized", "tokens": ["recognized"], "timestamps": [0.0]}

    monkeypatch.setattr(
        "worker.transcriber_worker.ZipformerSSLTranscriber.__init__", initialize_model
    )
    monkeypatch.setattr(
        "worker.transcriber_worker.ZipformerSSLTranscriber.transcribe", transcribe
    )
    settings = Settings(
        nats=queue.settings, worker=WorkerSettings(max_redeliver=2, retry_delay=0)
    )
    worker = TranscriberWorker(settings, queue, name="retry-test")
    await worker.initialize()
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run(stop))
    try:
        async with asyncio.timeout(10):
            while True:
                if task.done():
                    await task
                    raise RuntimeError("Worker stopped before processing the job")
                job = await queue.get_job("retry-job")
                result = await queue.get_txt("retry-job", Results.TRANSCRIPTION_JSON)
                duration = await queue.get_txt("retry-job", Results.DURATION_TXT)
                if (
                    result is not None and duration is not None
                ) or job.error_code is not None:
                    break
                await asyncio.sleep(0.05)

        assert len(calls) == 2
        if failures == 1:
            assert job.error_code is None
            assert json.loads(result)["text"] == "recognized"
            assert duration == "1.0"
            subscription = await queue.pull_subscribe(
                StreamName.JOBS, QueueName.RESULT_MAKE, "retry-result-test"
            )
            try:
                messages = await subscription.fetch(1, timeout=2)
                assert messages[0].data == b"retry-job"
                await messages[0].ack()
            finally:
                await subscription.unsubscribe()
        else:
            assert result is None
            assert job.error_code == ErrorCode.SERVICE_ERROR
            assert job.status == JobStatus.TR_TRANSCRIPTION
            assert job.error == "transcription failed"
    finally:
        stop.set()
        await asyncio.wait_for(task, timeout=5)

    await queue.nats.flush(timeout=1)
    info = await queue.js.consumer_info(StreamName.JOBS.value, worker.name)
    assert info.num_ack_pending == 0
