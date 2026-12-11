"""Tests for job queue management."""

import pytest
from unittest.mock import patch, MagicMock, Mock
from datetime import datetime, timezone
import json

import fakeredis

from common.config import JobSettings, RedisSettings
from common.exceptions import JobNotFoundError
from common.job_queue import JobManager
from common.models import JobStatus, TranscriptionJob


@pytest.fixture
def job_manager():
    """Create job manager with mocked Redis."""
    with patch("common.job_queue.redis.from_url"):
        with patch("common.job_queue.redis.Redis"):
            redis_settings = RedisSettings()
            job_settings = JobSettings()
            manager = JobManager(
                redis_settings=redis_settings, job_settings=job_settings
            )
            manager.redis_conn = MagicMock()
            manager.redis_conn.ping = MagicMock()
            manager.queue_transcribe = MagicMock()
            manager.queue_delete = MagicMock()
            return manager


class TestJobManager:
    """Tests for JobManager."""

    def test_close_releases_redis_resources(self, job_manager):
        """Test closing the manager releases its client and connection pool."""
        job_manager.connection_pool = MagicMock()

        job_manager.close()

        job_manager.redis_conn.close.assert_called_once_with()
        job_manager.connection_pool.disconnect.assert_called_once_with()

    def test_enqueue_transcribe_success(self, job_manager):
        """Test successful transcribe job enqueueing."""
        job_manager.redis_conn.set = MagicMock()
        job_manager.redis_conn.rpush = MagicMock()

        job_id = job_manager.enqueue_transcribe(
            job_id="test-job-123",
            file_path="/path/to/audio.wav",
            params={"recognizer": "ben"},
        )

        assert job_id == "test-job-123"
        job_manager.redis_conn.set.assert_called_once()
        job_manager.redis_conn.rpush.assert_called_once_with(
            "queue:transcribe", "test-job-123"
        )

    def test_enqueue_transcribe_with_generated_id(self, job_manager):
        """Test enqueue transcribe with generated job ID."""
        job_manager.redis_conn.set = MagicMock()
        job_manager.redis_conn.rpush = MagicMock()

        job_id = job_manager.enqueue_transcribe(
            job_id=None,
            file_path="/path/to/audio.wav",
            params={},
        )

        # Should generate a UUID
        assert job_id is not None
        assert len(job_id) == 36  # UUID format

    def test_enqueue_delete_success(self, job_manager):
        """Test successful delete job enqueueing."""
        # Mock get_job to return a valid job
        job = TranscriptionJob(
            id="test-job-id",
            status=JobStatus.COMPLETED,
            file_path="/path/to/file.wav",
            params={},
        )
        job_manager.get_job = MagicMock(return_value=job)
        job_manager.redis_conn.rpush = MagicMock()

        job_manager.enqueue_delete("test-job-id")

        job_manager.get_job.assert_called_once_with("test-job-id")
        job_manager.redis_conn.rpush.assert_called_once_with(
            "queue:delete", "test-job-id"
        )

    def test_enqueue_delete_job_not_found(self, job_manager):
        """Test delete enqueue when job doesn't exist."""
        job_manager.get_job = MagicMock(return_value=None)

        with pytest.raises(JobNotFoundError):
            job_manager.enqueue_delete("nonexistent-id")

    def test_get_job_success(self, job_manager):
        """Test successful job retrieval."""
        job_data = TranscriptionJob(
            id="test-job-id",
            status=JobStatus.UPLOADED,
            file_path="/path/to/audio.wav",
            params={},
        )
        job_manager.redis_conn.get = MagicMock(
            return_value=job_data.model_dump_json().encode()
        )

        job = job_manager.get_job("test-job-id")

        assert job is not None
        assert job.id == "test-job-id"
        assert job.status == JobStatus.UPLOADED
        assert job.file_path == "/path/to/audio.wav"

    def test_get_job_not_found(self, job_manager):
        """Test job retrieval when not found."""
        job_manager.redis_conn.get = MagicMock(return_value=None)

        job = job_manager.get_job("nonexistent-id")

        assert job is None

    def test_job_updates_preserve_expiry_and_cannot_recreate_expired_jobs(
        self, job_manager, monkeypatch
    ):
        monkeypatch.delenv("JOB_RESULT_TTL", raising=False)
        job_manager.redis_conn = fakeredis.FakeRedis(decode_responses=True)
        job_manager.job_settings = JobSettings()
        job_id = job_manager.enqueue_transcribe("job-id", "/uploads/audio.wav", {})
        assert 259198 <= job_manager.redis_conn.ttl(f"job:{job_id}") <= 259200

        job = job_manager.get_job(job_id)
        job_manager.redis_conn.expire(f"job:{job_id}", 30)
        job.progress = 50
        job_manager.update_job(job)
        assert 0 < job_manager.redis_conn.ttl(f"job:{job_id}") <= 30
        assert job_manager.get_job(job_id).progress == 50

        job_manager.redis_conn.delete(f"job:{job_id}")
        job_manager.update_job(job)
        assert job_manager.redis_conn.exists(f"job:{job_id}") == 0

    def test_remove_expired_queue_entries_keeps_live_jobs(self, job_manager):
        job_manager.redis_conn = fakeredis.FakeRedis(decode_responses=True)
        job_manager.redis_conn.set("job:live", "data", ex=259200)
        job_manager.redis_conn.rpush("queue:transcribe", "expired", "live", "expired")
        job_manager.redis_conn.rpush("queue:delete", "expired", "live")

        assert job_manager.remove_expired_queue_entries() == 3
        assert job_manager.redis_conn.lrange("queue:transcribe", 0, -1) == ["live"]
        assert job_manager.redis_conn.lrange("queue:delete", 0, -1) == ["live"]
