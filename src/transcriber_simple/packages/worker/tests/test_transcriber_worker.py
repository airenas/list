"""Tests for transcriber worker."""

from datetime import UTC, datetime
from unittest.mock import MagicMock, call, patch

import pytest
from common.exceptions import JobProcessingError
from common.models import JobStatus, TranscriptionJob
from worker.config import Settings
from worker.transcriber_worker import TranscriberWorker


@pytest.fixture
def make_worker(monkeypatch):
    """Create a worker without loading the speech-recognition model."""
    monkeypatch.setattr(
        "worker.transcriber_worker.ZipformerSSLTranscriber",
        MagicMock(),
    )
    monkeypatch.setattr("worker.transcriber_worker.JobManager", MagicMock())

    def factory(**kwargs):
        return TranscriberWorker(settings=Settings(), **kwargs)

    return factory


class TestTranscriberWorker:
    """Tests for TranscriberWorker initialization and configuration."""

    def test_worker_initialization(self, make_worker):
        """Test worker initializes with correct defaults."""
        worker = make_worker()

        assert worker.name == "transcribe-wrk"
        assert worker.queue_name == "transcribe"
        assert worker.running is False
        assert worker.redis_conn is None

    def test_worker_custom_initialization(self, make_worker):
        """Test worker initializes with custom parameters."""
        worker = make_worker(
            name="test-transcriber",
            queue_name="transcribe"
        )

        assert worker.name == "test-transcriber"
        assert worker.queue_name == "transcribe"
        assert worker.running is False
        assert worker.redis_conn is None

    def test_worker_redis_connection_error(self, make_worker):
        """Test worker handles Redis connection errors."""
        worker = make_worker()

        with (
            patch('worker.base_worker.redis.Redis') as mock_redis,
            patch('worker.base_worker.time.sleep'),
            pytest.raises(RuntimeError, match="Connection refused"),
        ):
            mock_redis.return_value.ping.side_effect = RuntimeError("Connection refused")
            worker.start()

        assert mock_redis.call_count == 5
        assert worker.running is False

    def test_worker_stop(self, make_worker):
        """Test worker can be stopped gracefully."""
        worker = make_worker()
        worker.redis_conn = MagicMock()

        worker.stop()

        worker.redis_conn.close.assert_called_once()
        assert worker.running is False

    def test_worker_stop_with_errors(self, make_worker):
        """Test worker stop handles errors gracefully."""
        worker = make_worker()
        worker.redis_conn = MagicMock()
        worker.redis_conn.close.side_effect = Exception("Close failed")

        # Should not raise, just log the error
        worker.stop()

        assert worker.running is False

    def test_worker_start_connection(self, make_worker):
        """Test worker establishes Redis connection on start."""
        worker = make_worker()

        with patch('worker.base_worker.redis.Redis') as mock_redis_class:
            mock_redis = mock_redis_class.return_value
            with patch.object(
                worker,
                '_process_jobs',
                side_effect=lambda: setattr(worker, 'running', False),
            ) as process_jobs:
                worker.start()

        mock_redis_class.assert_called_once_with(
            host=worker.settings.redis.host,
            port=worker.settings.redis.port,
            db=worker.settings.redis.db,
            password=worker.settings.redis.password,
            socket_timeout=worker.settings.redis.socket_timeout,
            socket_connect_timeout=worker.settings.redis.socket_connect_timeout,
            socket_keepalive=worker.settings.redis.socket_keepalive,
            decode_responses=True,
        )
        mock_redis.ping.assert_called_once_with()
        mock_redis.close.assert_called_once_with()
        process_jobs.assert_called_once_with()
        assert worker.running is False

    @patch('worker.transcriber_worker.JobManager')
    def test_worker_process_job_success(
        self,
        mock_job_manager_class,
        make_worker,
    ):
        """Test successful job processing."""
        job = TranscriptionJob(
            id="test-job-123",
            status=JobStatus.UPLOADED,
            file_path="/uploads/test-job-123/audio.wav",
            params={"recognizer": "ben"},
            started_at=datetime.now(UTC),
            status_at=datetime.now(UTC),
            progress=10,
            error_code=None,
            error="",
            result=None,
            retry_count=0,
        )
        mock_job_manager = MagicMock()
        mock_job_manager.get_job.return_value = job
        mock_job_manager_class.return_value = mock_job_manager

        worker = make_worker()
        transcription = {"text": "recognized words"}
        worker.transcriber.transcribe.return_value = transcription

        result = worker._process_job("test-job-123")

        mock_job_manager.get_job.assert_called_once_with("test-job-123")
        mock_job_manager.update_job.assert_has_calls([
            call(job),
            call(job),
        ])
        assert mock_job_manager.update_job.call_count == 2
        assert mock_job_manager.publish_job_update.call_count == 2
        worker.transcriber.transcribe.assert_called_once_with(job.file_path)
        assert job.status is JobStatus.COMPLETED
        assert job.progress == 100
        assert job.result == "recognized words"
        assert result == {
            "job_id": job.id,
            "status": "completed",
            "result": transcription,
        }

    @patch('worker.transcriber_worker.JobManager')
    def test_worker_process_job_not_found(self, mock_job_manager_class, make_worker):
        """Test handling when job not found."""
        mock_job_manager = MagicMock()
        mock_job_manager.get_job.return_value = None
        mock_job_manager_class.return_value = mock_job_manager

        worker = make_worker()

        with pytest.raises(JobProcessingError, match="Job not found"):
            worker._process_job("missing-job-id")

        assert mock_job_manager.get_job.call_count == 2
        mock_job_manager.get_job.assert_called_with("missing-job-id")
        mock_job_manager.update_job.assert_not_called()

    @patch('common.job_queue.JobManager')
    def test_job_retry_logic(self, mock_job_manager_class, make_worker):
        """Test that failed jobs are re-queued for retry."""
        worker = make_worker()
        worker.redis_conn = MagicMock()
        job = TranscriptionJob(
            id="test-job-retry",
            status=JobStatus.TR_TRANSCRIPTION,
            file_path="/uploads/test-job-retry/audio.wav",
            params={},
            started_at=datetime.now(UTC),
            status_at=datetime.now(UTC),
            progress=50,
            error_code=None,
            error="Transcription failed",
            result=None,
            retry_count=0,
        )
        mock_job_manager = mock_job_manager_class.return_value
        mock_job_manager.get_job.return_value = job
        worker.job_function = MagicMock(side_effect=RuntimeError("Transcription failed"))
        pop_count = 0

        def pop_job(*args, **kwargs):
            nonlocal pop_count
            pop_count += 1
            if pop_count == 1:
                return ("queue:transcribe", job.id)
            worker.running = False
            return None

        worker.redis_conn.blpop.side_effect = pop_job
        worker.running = True
        worker._process_jobs()

        mock_job_manager_class.assert_called_once_with(
            worker.settings.redis,
            worker.settings.job,
        )
        mock_job_manager.update_job.assert_called_once_with(job)
        worker.redis_conn.rpush.assert_called_once_with("queue:transcribe", job.id)
        assert job.retry_count == 1
