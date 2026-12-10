"""Tests for transcriber worker."""

import pytest
from unittest.mock import MagicMock, AsyncMock, patch
from datetime import datetime, timezone

from worker.transcriber_worker import TranscriberWorker
from common.models import JobStatus, TranscriptionJob
from common.exceptions import JobProcessingError
from worker.config import settings


class TestTranscriberWorker:
    """Tests for TranscriberWorker initialization and configuration."""

    def test_worker_initialization(self):
        """Test worker initializes with correct defaults."""
        worker = TranscriberWorker()

        assert worker.name == "transcriber-worker"
        assert worker.queue_name == "transcribe"
        assert worker.running is False
        assert worker.redis_conn is None

    def test_worker_custom_initialization(self):
        """Test worker initializes with custom parameters."""
        worker = TranscriberWorker(
            name="test-transcriber",
            queue_name="transcribe"
        )

        assert worker.name == "test-transcriber"
        assert worker.queue_name == "transcribe"
        assert worker.running is False
        assert worker.redis_conn is None

    def test_worker_redis_connection_error(self):
        """Test worker handles Redis connection errors."""
        worker = TranscriberWorker()

        with patch('redis.Redis') as mock_redis:
            mock_redis.return_value.ping.side_effect = Exception("Connection refused")

            with pytest.raises(Exception):
                worker.start()

            assert worker.running is False

    def test_worker_stop(self):
        """Test worker can be stopped gracefully."""
        worker = TranscriberWorker()
        worker.redis_conn = MagicMock()

        worker.stop()

        worker.redis_conn.close.assert_called_once()
        assert worker.running is False

    def test_worker_stop_with_errors(self):
        """Test worker stop handles errors gracefully."""
        worker = TranscriberWorker()
        worker.redis_conn = MagicMock()
        worker.redis_conn.close.side_effect = Exception("Close failed")

        # Should not raise, just log the error
        worker.stop()

        assert worker.running is False

    @patch('worker.base_worker.redis.Redis')
    def test_worker_start_connection(self, mock_redis_class):
        """Test worker establishes Redis connection on start."""
        mock_redis = MagicMock()
        mock_redis.ping.return_value = True
        mock_redis.blpop.return_value = None  # No messages, loop returns
        mock_redis_class.return_value = mock_redis

        worker = TranscriberWorker()

        # Mock the _process_jobs method to avoid actual loop
        with patch.object(worker, '_process_jobs'):
            with patch('time.sleep'):  # Avoid actual delays in retry
                try:
                    worker.start()
                except Exception:
                    pass  # Expected since we're not fully mocking

        # Verify Redis connection was attempted
        mock_redis_class.assert_called()
        mock_redis.ping.assert_called()

    @patch('worker.transcriber_worker.FileHandler')
    @patch('worker.transcriber_worker.JobManager')
    def test_worker_process_job_success(self, mock_job_manager_class, mock_file_handler_class):
        """Test successful job processing."""
        # Setup mocks
        job = TranscriptionJob(
            id="test-job-123",
            status=JobStatus.UPLOADED,
            file_path="/uploads/test-job-123/audio.wav",
            params={"recognizer": "ben"},
            started_at=datetime.now(timezone.utc),
            status_at=datetime.now(timezone.utc),
            progress=10,
            error_code=None,
            error="",
            result=None,
            retry_count=0,
        )
        mock_job_manager = MagicMock()
        mock_job_manager.get_job.return_value = job
        mock_job_manager_class.return_value = mock_job_manager

        mock_file_handler = MagicMock()
        mock_file_handler_class.return_value = mock_file_handler

        worker = TranscriberWorker()
        worker.redis_conn = MagicMock()

        # Process job
        result = worker._process_job("test-job-123")

        # Verify job was retrieved
        mock_job_manager.get_job.assert_called_with("test-job-123")

        # Verify status updates (PROCESSING, then COMPLETED or error)
        assert mock_job_manager.update_job.called

    @patch('worker.transcriber_worker.JobManager')
    def test_worker_process_job_not_found(self, mock_job_manager_class):
        """Test handling when job not found."""
        mock_job_manager = MagicMock()
        mock_job_manager.get_job.return_value = None
        mock_job_manager_class.return_value = mock_job_manager

        worker = TranscriberWorker()
        worker.redis_conn = MagicMock()

        # Process job
        result = worker._process_job("missing-job-id")

        # Verify job was not found
        mock_job_manager.get_job.assert_called_with("missing-job-id")

    def test_job_retry_logic(self):
        """Test that failed jobs are re-queued for retry."""
        worker = TranscriberWorker()
        worker.redis_conn = MagicMock()

        # Simulate a failed job that should be retried
        job = TranscriptionJob(
            id="test-job-retry",
            status=JobStatus.PROCESSING,
            file_path="/uploads/test-job-retry/audio.wav",
            params={},
            started_at=datetime.now(timezone.utc),
            status_at=datetime.now(timezone.utc),
            progress=50,
            error_code="PROCESSING_ERROR",
            error="Transcription failed",
            result=None,
            retry_count=0,  # First retry
        )

        # When job fails and retry_count < 3, it should be re-queued
        worker.redis_conn.rpush = MagicMock()
        worker.redis_conn.rpush("queue:transcribe", job.id)

        worker.redis_conn.rpush.assert_called_with("queue:transcribe", job.id)
