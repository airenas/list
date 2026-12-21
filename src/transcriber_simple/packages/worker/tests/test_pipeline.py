"""End-to-end worker pipeline with real HTTP and NATS servers."""

import asyncio
import io
import json
import socket
import wave
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
import uvicorn
from common.config import NatsSettings
from common.models import AUDIO_16k_NAME, JobStatus, QueueName, Results, StreamName
from common.worker.base_worker import BaseWorker
from common.worker.config import Settings as WorkerSettings
from common.worker.config import WorkerName
from common.worker.config import WorkerSettings as WorkerConfig
from gateway.api import APIServer
from gateway.config import Settings as GatewaySettings
from nats.js.errors import NotFoundError
from pytest_nats import NatsServer
from worker.app import WORKERS, WorkerApp
from worker.convert_worker import ConvertWorker
from worker.number_normalizer import NumberNormalizer
from worker.result_make_worker import make_lattice


@pytest_asyncio.fixture
async def api(
    nats_server: NatsServer,
) -> AsyncIterator[tuple[httpx.AsyncClient, APIServer]]:
    api = APIServer(GatewaySettings(nats=NatsSettings(url=nats_server.url)))
    server = uvicorn.Server(
        uvicorn.Config(api.get_app(), log_level="error", lifespan="on")
    )
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    port = sock.getsockname()[1]
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        async with asyncio.timeout(10):
            while not server.started:
                if task.done():
                    await task
                    raise RuntimeError("API server exited before starting")
                await asyncio.sleep(0.01)
        async with httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=5
        ) as client:
            yield client, api
    finally:
        server.should_exit = True
        try:
            await asyncio.wait_for(task, timeout=10)
        finally:
            sock.close()


@pytest.mark.parametrize("merge_failures", [0, 1, 2])
async def test_worker_pipeline(
    api: tuple[httpx.AsyncClient, APIServer],
    nats_server: NatsServer,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    merge_failures: int,
):
    client, api_server = api
    input_audio = b"original audio"
    audio_buffer = io.BytesIO()
    with wave.open(audio_buffer, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16000)
        audio.writeframes(b"\0\0" * 32000)
    converted_audio = audio_buffer.getvalue()
    rttm = "SPEAKER audio 1 0.0 2.0 <NA> <NA> speaker1 <NA> <NA>\n"
    transcription = {
        "text": "trys minutės",
        "tokens": ["trys", " minutės"],
        "timestamps": [0.0, 1.0],
    }
    normalize = [
        {
            "result": "3 min.",
            "spans": [
                {"from": 0, "text": "3", "to": 0},
                {"from": 1, "text": "min.", "to": 1},
            ],
            "text": "trys minutės",
        }
    ]

    calls = []
    merge_attempts = []
    converted = asyncio.Event()

    def fake_convert(src: str, dst: str) -> None:
        assert Path(src).read_bytes() == input_audio
        calls.append("convert")
        Path(dst).write_bytes(converted_audio)

    def fake_model_init(self, model_path: str) -> None:
        self.asr = None

    def fake_transcribe(self, path: str) -> dict:
        assert Path(path).read_bytes() == converted_audio
        calls.append("transcribe")
        return transcription

    def make_result(words):
        merge_attempts.append(1)
        if len(merge_attempts) <= merge_failures:
            raise RuntimeError("result merge failed")
        return make_lattice(words)

    original_normalize = NumberNormalizer.normalize

    async def normalize_with_mock(self, client, texts):
        def respond(request):
            assert request.url.params["full"] == "1"
            assert json.loads(request.content) == [{"text": "trys minutės"}]
            return httpx.Response(
                200,
                json=normalize,
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as mock:
            return await original_normalize(self, mock, texts)

    original_convert = ConvertWorker._convert

    async def record_conversion(self, file_path, job):
        result = await original_convert(self, file_path, job)
        converted.set()
        return result

    class FakeDiarizationWorker(BaseWorker):
        def stream(self) -> StreamName:
            return StreamName.JOBS

        def queue(self) -> QueueName:
            return QueueName.DIARIZE

        async def _process(self, job) -> dict:
            await asyncio.wait_for(converted.wait(), timeout=10)
            # Let result-making acknowledge the transcription-only notification first.
            async with asyncio.timeout(10):
                while True:
                    try:
                        info = await self.nats.js.consumer_info(
                            StreamName.JOBS.value, WorkerName.RESULT_MAKE.value
                        )
                    except NotFoundError:
                        await asyncio.sleep(0.01)
                        continue
                    if info.ack_floor.consumer_seq >= 1:
                        break
                    await asyncio.sleep(0.01)
            async with self.nats.temp_audio(job.id, AUDIO_16k_NAME) as audio_path:
                assert audio_path.read_bytes() == converted_audio
            calls.append("diarize")
            await self.nats.save_result_file(rttm, job.id, Results.DIARIZATION_RTTM)
            await self.nats.publish(QueueName.RESULT_MAKE, job.id)
            return {}

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("worker.convert_worker.convert", fake_convert)
    monkeypatch.setattr(ConvertWorker, "_convert", record_conversion)
    monkeypatch.setattr(
        "worker.transcriber_worker.ZipformerSSLTranscriber.__init__", fake_model_init
    )
    monkeypatch.setattr(
        "worker.transcriber_worker.ZipformerSSLTranscriber.transcribe", fake_transcribe
    )
    monkeypatch.setattr("worker.result_make_worker.make_lattice", make_result)
    monkeypatch.setattr(NumberNormalizer, "normalize", normalize_with_mock)
    monkeypatch.setitem(WORKERS, WorkerName.DIARIZE, FakeDiarizationWorker)

    stop_events = []

    def register_signal(sig, callback, *args):
        stop_events.append(args[-1])

    monkeypatch.setattr(
        asyncio.get_running_loop(), "add_signal_handler", register_signal
    )
    worker = WorkerApp(
        WorkerSettings(
            nats=NatsSettings(url=nats_server.url),
            worker=WorkerConfig(
                max_redeliver=2,
                retry_delay=0,
                invnorm_url="http://normalizer/invnorm_num",
            ),
        )
    )
    worker_task = asyncio.create_task(worker.start())
    try:
        response = await client.post(
            "/tr01/transcriber/upload",
            data={"numberOfSpeakers": "1"},
            files={"file": ("sample.wav", input_audio, "audio/wav")},
        )
        assert response.status_code == 202
        job_id = response.json()["id"]

        async with asyncio.timeout(20):
            while True:
                if worker_task.done():
                    await worker_task
                    raise RuntimeError("Worker stopped before completing the job")
                response = await client.get(f"/tr01/status.service/status/{job_id}")
                assert response.status_code == 200
                status = response.json()
                if status["status"] == JobStatus.COMPLETED.value or status["errorCode"]:
                    break
                await asyncio.sleep(0.05)

        assert sorted(calls) == ["convert", "diarize", "transcribe"]
        assert len(merge_attempts) == min(merge_failures + 1, 2)
        expected_deliveries = 1 + len(merge_attempts)
        async with asyncio.timeout(5):
            while True:
                info = await api_server.nats.js.consumer_info(
                    StreamName.JOBS.value, WorkerName.RESULT_MAKE.value
                )
                if info.ack_floor.consumer_seq >= expected_deliveries:
                    break
                await asyncio.sleep(0.01)
        assert info.delivered.consumer_seq == expected_deliveries
        assert info.num_ack_pending == 0
        result_url = f"/tr01/result.service/result/{job_id}"
        if merge_failures < 2:
            assert status["status"] == JobStatus.COMPLETED.value
            assert not status["errorCode"]
            assert status["progress"] == 100
            assert status["recognizedText"] == "3 min."
            assert set(status["avResults"]) == {
                Results.RESULT_FINAL_TXT.value,
                Results.LATTICE_RESULT.value,
            }
            response = await client.get(
                f"{result_url}/{Results.RESULT_FINAL_TXT.value}"
            )
            assert response.status_code == 200
            assert response.text == "3 min."
            response = await client.get(f"{result_url}/{Results.LATTICE_RESULT.value}")
            assert response.status_code == 200
            assert response.text == "# 1 S0000\n1 0 1 3\n1 1 2 min.\n"
        else:
            assert status["status"] == JobStatus.TR_RESULT_MAKE.value
            assert status["errorCode"] == "SERVICE_ERROR"
            assert "result merge failed" in status["error"]
            response = await client.get(
                f"{result_url}/{Results.RESULT_FINAL_TXT.value}"
            )
            assert response.status_code == 404
            await api_server.nats.publish(QueueName.RESULT_MAKE, job_id)
            async with asyncio.timeout(5):
                while True:
                    info = await api_server.nats.js.consumer_info(
                        StreamName.JOBS.value, WorkerName.RESULT_MAKE.value
                    )
                    if info.ack_floor.consumer_seq >= expected_deliveries + 1:
                        break
                    await asyncio.sleep(0.01)
            response = await client.get(f"/tr01/status.service/status/{job_id}")
            assert response.json()["status"] == JobStatus.COMPLETED.value
            assert not response.json()["errorCode"]
            assert len(merge_attempts) == 3
            response = await client.get(
                f"{result_url}/{Results.RESULT_FINAL_TXT.value}"
            )
            assert response.status_code == 200
            assert response.text == "3 min."

        assert await api_server.nats.get_txt(job_id, Results.DIARIZATION_RTTM) == rttm
    finally:
        if stop_events:
            stop_events[0].set()
        else:
            worker_task.cancel()
        await asyncio.wait_for(worker_task, timeout=10)
