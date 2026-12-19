"""Diarization worker integration tests with real NATS."""

import asyncio
import io
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import pytest_asyncio
from common.config import NatsSettings
from common.models import (
    AUDIO_16k_NAME,
    ErrorCode,
    JobStatus,
    QueueName,
    Results,
    StreamName,
)
from common.nats_queue import NatsQueue
from common.worker.config import WorkerSettings
from nats.errors import TimeoutError as NatsTimeoutError
from pytest_nats import GitHub, NatsServer, nats_server_fixture

from worker_dia.config import Settings
from worker_dia.diarization_worker import DiarizationWorker

nats_server = nats_server_fixture(GitHub("2.12.15"), jetstream=True)


@pytest_asyncio.fixture
async def queue(nats_server: NatsServer) -> AsyncIterator[NatsQueue]:
    queue = NatsQueue(NatsSettings(url=nats_server.url))
    try:
        await queue.startup()
        yield queue
    finally:
        await queue.close()


@pytest.mark.parametrize("failures", [0, 1, 2])
async def test_diarization_success_retry_and_error(
    queue: NatsQueue, monkeypatch: pytest.MonkeyPatch, failures: int
):
    job_id = "diarization-job"
    audio = b"converted audio"
    rttm = "SPEAKER audio 1 0.0 2.0 <NA> <NA> speaker1 <NA> <NA>\n"
    await queue.save_audio_file(io.BytesIO(audio), job_id, AUDIO_16k_NAME)
    await queue.start_job(job_id, "audio.wav", {"number_of_speakers": 2})
    await queue.set_job_status(job_id, JobStatus.TR_TRANSCRIPTION, 35)
    await queue.publish(QueueName.DIARIZE, job_id)

    calls = []

    def diarize(self, audio_path: Path, number_of_speakers: int | None):
        assert audio_path.read_bytes() == audio
        assert number_of_speakers == 2
        calls.append(audio_path)
        if len(calls) <= failures:
            raise RuntimeError("diarization failed")
        return rttm

    monkeypatch.setattr(DiarizationWorker, "_diarize", diarize)
    settings = Settings(
        nats=queue.settings, worker=WorkerSettings(max_redeliver=2, retry_delay=0)
    )
    worker = DiarizationWorker(settings, queue, name="diarization-test")
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run(stop))
    try:
        async with asyncio.timeout(10):
            while True:
                if task.done():
                    await task
                    raise RuntimeError(
                        "Diarization worker stopped before processing the job"
                    )
                job = await queue.get_job(job_id)
                result = await queue.get_txt(job_id, Results.DIARIZATION_RTTM)
                if result is not None or job.error_code is not None:
                    break
                await asyncio.sleep(0.05)

        assert len(calls) == min(failures + 1, 2)
        assert job.status == JobStatus.TR_TRANSCRIPTION
        if failures < 2:
            assert job.error_code is None
            assert result == rttm
            subscription = await queue.pull_subscribe(
                StreamName.JOBS, QueueName.RESULT_MAKE, "diarization-result-test"
            )
            try:
                messages = await subscription.fetch(1, timeout=2)
                assert messages[0].data.decode() == job_id
                await messages[0].ack()
            finally:
                await subscription.unsubscribe()
        else:
            assert result is None
            assert job.error_code == ErrorCode.SERVICE_ERROR
            assert job.error == "diarization failed"
    finally:
        stop.set()
        await asyncio.wait_for(task, timeout=5)

    await queue.nats.flush(timeout=1)
    info = await queue.js.consumer_info(StreamName.JOBS.value, worker.name)
    assert info.delivered.consumer_seq == min(failures + 1, 2)
    assert info.num_ack_pending == 0
    if failures:
        assert await queue.get_tmp_error(job_id) == "diarization failed"
    if failures == 2:
        subscription = await queue.pull_subscribe(
            StreamName.JOBS, QueueName.RESULT_MAKE, "diarization-result-test"
        )
        try:
            with pytest.raises(NatsTimeoutError):
                await subscription.fetch(1, timeout=0.2)
        finally:
            await subscription.unsubscribe()
