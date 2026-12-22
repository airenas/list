"""HTTP integration tests against a real API server and NATS."""

import asyncio
import json
import socket
from collections.abc import AsyncIterator

import httpx
import pytest
import pytest_asyncio
import uvicorn
import websockets
from common.config import NatsSettings
from common.models import JobStatus, KVKeys, QueueName, Results, StreamName
from common.nats_queue import NatsQueue, audio_key
from gateway.api import APIServer
from gateway.config import Settings
from nats.js.errors import KeyNotFoundError, ObjectNotFoundError
from pytest_nats import GitHub, NatsServer, nats_server_fixture
from websockets.exceptions import ConnectionClosedOK

nats_server = nats_server_fixture(GitHub("2.12.15"), jetstream=True)


@pytest_asyncio.fixture
async def queue(nats_server: NatsServer) -> AsyncIterator[NatsQueue]:
    queue = NatsQueue(NatsSettings(url=nats_server.url))
    try:
        await queue.startup()
        yield queue
    finally:
        await queue.close()


@pytest_asyncio.fixture
async def client(nats_server: NatsServer) -> AsyncIterator[httpx.AsyncClient]:
    app = APIServer(Settings(nats=NatsSettings(url=nats_server.url))).get_app()
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="on"))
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
            yield client
    finally:
        server.should_exit = True
        try:
            await asyncio.wait_for(task, timeout=10)
        finally:
            sock.close()


async def test_health(client: httpx.AsyncClient):
    response = await client.get("/tr01/transcriber/live")

    assert response.status_code == 200
    assert response.json() == {"status": "healthy", "nats": "connected"}


@pytest.mark.parametrize("already_failed", [False, True])
async def test_status_subscription_closes_on_error(
    client: httpx.AsyncClient, queue: NatsQueue, already_failed: bool
):
    await queue.start_job("error-job", "audio.wav", {})
    await queue.set_job_status("error-job", JobStatus.TR_RESULT_MAKE, 90)
    if already_failed:
        await queue.set_job_error("error-job", error_str="result merge failed")

    url = str(client.base_url).replace("http://", "ws://", 1).rstrip("/")
    async with websockets.connect(f"{url}/tr01/status.service/subscribe") as websocket:
        await websocket.send("error-job")
        status = json.loads(await asyncio.wait_for(websocket.recv(), timeout=5))
        if not already_failed:
            assert not status["errorCode"]
            await queue.set_job_error("error-job", error_str="result merge failed")
            status = json.loads(await asyncio.wait_for(websocket.recv(), timeout=5))

        assert status["status"] == JobStatus.TR_RESULT_MAKE.value
        assert status["errorCode"] == "SERVICE_ERROR"
        assert status["error"] == "result merge failed"
        with pytest.raises(ConnectionClosedOK):
            await asyncio.wait_for(websocket.recv(), timeout=5)


async def test_upload_and_status(client: httpx.AsyncClient, queue: NatsQueue):
    audio = b"audio file content"
    response = await client.post(
        "/tr01/transcriber/upload",
        data={"recognizer": "ben", "numberOfSpeakers": "1"},
        files={"file": ("test.wav", audio, "audio/wav")},
    )

    assert response.status_code == 202
    job_id = response.json()["id"]
    assert job_id
    job = await queue.get_job(job_id)
    assert job is not None
    assert job.status == JobStatus.UPLOADED
    assert job.file == "audio.wav"
    assert job.params == {
        "original_file": "test.wav",
        "recognizer": "ben",
        "number_of_speakers": 1,
    }
    stored_audio = await queue.audio_store.get(audio_key(job_id, job.file))
    assert stored_audio.data == audio
    subscription = await queue.pull_subscribe(StreamName.JOBS, QueueName.START, "test")
    try:
        messages = await subscription.fetch(1, timeout=2)
        assert messages[0].data.decode() == job_id
        await messages[0].ack()
    finally:
        await subscription.unsubscribe()

    response = await client.get(f"/tr01/status.service/status/{job_id}")
    assert response.status_code == 200
    assert response.json()["id"] == job_id
    assert response.json()["status"] == JobStatus.UPLOADED.value
    assert response.json()["progress"] == 10


@pytest.mark.parametrize(
    ("filename", "content"),
    [("test.txt", b"unsupported"), ("test.wav", b"")],
)
async def test_upload_rejects_invalid_files(
    client: httpx.AsyncClient, filename, content
):
    response = await client.post(
        "/tr01/transcriber/upload",
        files={"file": (filename, content)},
    )
    assert response.status_code == 400


async def test_status_job_not_found(client: httpx.AsyncClient):
    response = await client.get("/tr01/status.service/status/nonexistent")
    assert response.status_code == 404


async def test_result_file(client: httpx.AsyncClient, queue: NatsQueue):
    response = await client.post(
        "/tr01/transcriber/upload",
        files={"file": ("test.wav", b"audio")},
    )
    assert response.status_code == 202
    job_id = response.json()["id"]
    result_url = (
        f"/tr01/result.service/result/{job_id}/{Results.RESULT_FINAL_TXT.value}"
    )

    assert (await client.get(result_url)).status_code == 404
    job = await queue.get_job(job_id)
    assert job is not None
    job.status = JobStatus.COMPLETED
    job.available_results = [Results.RESULT_FINAL_TXT.value]
    await queue.update_job(job)
    assert (await client.get(result_url)).status_code == 404
    await queue.save_result_file("Transcribed text", job_id, Results.RESULT_FINAL_TXT)

    response = await client.get(result_url)
    assert response.status_code == 200
    assert response.text == "Transcribed text"
    assert response.headers["content-type"].startswith("text/plain")
    missing_job = f"/tr01/result.service/result/missing/{Results.RESULT_TXT.value}"
    missing_result = f"/tr01/result.service/result/{job_id}/{Results.RESULT_TXT.value}"
    assert (await client.get(missing_job)).status_code == 404
    assert (await client.get(missing_result)).status_code == 404


async def test_clean_job(client: httpx.AsyncClient, queue: NatsQueue):
    response = await client.post(
        "/tr01/transcriber/upload",
        files={"file": ("test.wav", b"audio")},
    )
    assert response.status_code == 202
    job_id = response.json()["id"]
    await queue.save_result_file("result", job_id, Results.RESULT_TXT)
    ready_key = f"{job_id}/{KVKeys.RESULT_READY.value}"
    await queue.jobs_kv.create(ready_key, b"1")

    response = await client.delete(f"/tr01/clean.service/{job_id}")
    assert response.status_code == 200
    assert response.json() == "OK"
    assert await queue.get_job(job_id) is None
    assert not await queue.result_exists(job_id, Results.RESULT_TXT)
    with pytest.raises(ObjectNotFoundError):
        await queue.audio_store.get(audio_key(job_id, "audio.wav"))
    with pytest.raises(KeyNotFoundError):
        await queue.jobs_kv.get(ready_key)
    assert (
        await client.get(f"/tr01/status.service/status/{job_id}")
    ).status_code == 404
