"""Tests for API endpoints."""

import pytest
from io import BytesIO
from unittest.mock import AsyncMock, MagicMock, patch
from fastapi.testclient import TestClient
from numpy.f2py.crackfortran import ignorecontains

from gateway.api import APIServer
from common.models import JobStatus, TranscriptionJob, Results
from gateway.config import Settings


@pytest.fixture
def api_server():
    """Create API server for testing."""
    settings = Settings()

    server = APIServer(settings=settings)
    server.job_manager = MagicMock()
    server.file_handler = MagicMock()
    # Make async methods async-aware
    server.file_handler.save_file_stream = AsyncMock()
    return server


@pytest.fixture
def api_server_with_real_file_handler():
    """Create API server with real file handler for validation testing."""
    settings = Settings()
    server = APIServer(settings=settings)
    server.job_manager = MagicMock()
    # Keep real file_handler for validation tests
    return server


@pytest.fixture
def client(api_server):
    """Create test client."""
    return TestClient(api_server.get_app())


@pytest.fixture
def client_with_real_file_handler(api_server_with_real_file_handler):
    """Create test client with real file handler."""
    return TestClient(api_server_with_real_file_handler.get_app())


def test_shutdown_closes_job_manager(api_server):
    """Test API shutdown closes its Redis-backed job manager."""
    job_manager = MagicMock()
    with (
        patch("gateway.api.JobManager", return_value=job_manager),
        TestClient(api_server.get_app()),
    ):
        pass

    job_manager.close.assert_called_once_with()


class TestUploadEndpoint:
    """Tests for file upload endpoint."""

    def test_upload_success(self, client, api_server):
        """Test successful file upload."""
        api_server.file_handler.save_file_stream = AsyncMock(
            return_value="/uploads/some-id/audio.wav"
        )

        file_content = b"audio file content"
        response = client.post(
            "/tr01/transcriber/upload",
            files={"file": ("test.wav", BytesIO(file_content))},
        )

        assert response.status_code == 202
        data = response.json()
        assert "id" in data
        assert isinstance(data["id"], str)
        assert len(data["id"]) > 0

    def test_upload_with_parameters(self, client, api_server):
        """Test file upload with recognizer and numberOfSpeakers parameters."""
        api_server.file_handler.save_file_stream = AsyncMock(
            return_value="/uploads/some-id/audio.wav"
        )

        file_content = b"audio file content"
        response = client.post(
            "/tr01/transcriber/upload",
            data={"recognizer": "ben", "numberOfSpeakers": "1"},
            files={"file": ("test.wav", BytesIO(file_content))},
        )

        assert response.status_code == 202
        data = response.json()
        assert "id" in data
        assert isinstance(data["id"], str)
        # Verify parameters were passed to enqueue_transcribe
        call_kwargs = api_server.job_manager.enqueue_transcribe.call_args[1]
        assert call_kwargs["params"]["recognizer"] == "ben"
        assert call_kwargs["params"]["numberOfSpeakers"] == 1

    @pytest.mark.skip(reason="very long")
    def test_upload_file_too_large(
        self, client_with_real_file_handler, api_server_with_real_file_handler
    ):
        """Test upload with file exceeding max size."""
        api_server_with_real_file_handler.job_manager.enqueue_transcribe = MagicMock(
            return_value="test-job-id-large"
        )

        # Create a file larger than default max (500MB)
        large_content = b"x" * (600 * 1024 * 1024)

        response = client_with_real_file_handler.post(
            "/tr01/transcriber/upload",
            files={"file": ("large.wav", BytesIO(large_content))},
        )

        assert response.status_code == 413

    def test_upload_unsupported_format(
        self, client_with_real_file_handler, api_server_with_real_file_handler
    ):
        """Test upload with unsupported file format."""
        api_server_with_real_file_handler.job_manager.enqueue_transcribe = MagicMock(
            return_value="test-job-id-fmt"
        )

        response = client_with_real_file_handler.post(
            "/tr01/transcriber/upload",
            files={"file": ("test.txt", BytesIO(b"text content"))},
        )

        assert response.status_code == 400


class TestStatusEndpoint:
    """Tests for status endpoint."""

    def test_status_success(self, client, api_server):
        """Test successful status check."""
        api_server.job_manager.get_job = MagicMock(
            return_value=TranscriptionJob(
                id="test-job-id",
                status=JobStatus.TR_TRANSCRIPTION,
                progress=50,
                error=None,
                error_code=None,
                file_path="/uploads/audio.wav",
                started_at=None,
                status_at=None,
                result=None,
                available_results=[],
                metadata={},
            )
        )

        response = client.get("/tr01/status.service/status/test-job-id")

        assert response.status_code == 200
        data = response.json()
        assert data["id"] == "test-job-id"
        assert data["status"] == "Transcription"
        assert data["avResults"] == []
        assert data["progress"] == 50

    def test_status_job_not_found(self, client, api_server):
        """Test status check for non-existent job."""
        api_server.job_manager.get_job = MagicMock(return_value=None)

        response = client.get("/tr01/status.service/status/nonexistent")

        assert response.status_code == 404


class TestResultEndpoint:
    """Tests for result endpoint."""

    def test_result_success(self, client, api_server):
        """Test successful result retrieval."""
        api_server.job_manager.get_job = MagicMock(
            return_value=MagicMock(
                job_id="test-job-id",
                status=JobStatus.COMPLETED,
                result="Transcribed text",
                available_results=[Results.RESULT_FINAL_TXT.value],
                error=None,
            )
        )

        response = client.get(
            f"/tr01/result.service/result/test-job-id/{Results.RESULT_FINAL_TXT.value}"
        )

        assert response.status_code == 200
        data = response.text
        assert data == "Transcribed text"

    def test_result_job_not_found(self, client, api_server):
        """Test result retrieval for non-existent job."""
        api_server.job_manager.get_job = MagicMock(return_value=None)

        response = client.get(
            f"/tr01/result.service/result/nonexistent/{Results.RESULT_FINAL_TXT.value}"
        )

        assert response.status_code == 404

    def test_result_not_found_file(self, client, api_server):
        """Test successful result retrieval."""
        api_server.job_manager.get_job = MagicMock(
            return_value=MagicMock(
                job_id="test-job-id",
                status=JobStatus.COMPLETED,
                result="Transcribed text",
                available_results=[Results.RESULT_FINAL_TXT.value],
                error=None,
            )
        )

        response = client.get(
            f"/tr01/result.service/result/test-job-id/{Results.RESULT_TXT.value}"
        )

        assert response.status_code == 404

    def test_result_job_not_completed(self, client, api_server):
        """Test result retrieval for non-completed job."""
        api_server.job_manager.get_job = MagicMock(
            return_value=MagicMock(
                job_id="test-job-id",
                status=JobStatus.TR_TRANSCRIPTION,
                result=None,
                available_results=[],
                error=None,
            )
        )

        response = client.get(
            f"/tr01/result.service/result/test-job-id/{Results.RESULT_FINAL_TXT.value}"
        )

        assert response.status_code == 404


class TestCleanEndpoint:
    """Tests for cleanup endpoint."""

    def test_clean_all_jobs(self, client, api_server):
        """Test cleaning all jobs."""
        api_server.job_manager.get_job = MagicMock(
            return_value=TranscriptionJob(
                id="test-job-id",
                status=JobStatus.COMPLETED,
            )
        )
        api_server.job_manager.enqueue_delete = MagicMock(return_value=None)

        response = client.delete("/tr01/clean.service/test-job-id")

        assert response.status_code == 200
        data = response.json()
        assert data["cleaned_count"] == 1


class TestHealthEndpoint:
    """Tests for health check endpoint."""

    def test_health_check_healthy(self, client, api_server):
        """Test health check when service is healthy."""
        api_server.job_manager.redis_conn = MagicMock()
        api_server.job_manager.redis_conn.ping = MagicMock()

        response = client.get("/tr01/transcriber/live")

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "healthy"
        assert data["redis"] == "connected"

    def test_health_check_unhealthy(self, client, api_server):
        """Test health check when Redis is unavailable."""
        api_server.job_manager = None

        response = client.get("/tr01/transcriber/live")

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "initializing"
        assert data["redis"] == "not_connected"
