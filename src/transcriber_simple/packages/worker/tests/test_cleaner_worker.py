"""Tests for cleaner worker."""

import pytest
from unittest.mock import MagicMock, patch
from datetime import datetime, timezone

from worker.cleaner_worker import CleanerWorker
from common.models import JobStatus, TranscriptionJob
from common.exceptions import JobNotFoundError
from worker.config import settings


class TestCleanerWorker:
    """Tests for CleanerWorker initialization and configuration."""

    def test_worker_initialization(self):
        """Test worker initializes with correct defaults."""
        worker = CleanerWorker()

        assert worker.name == "cleaner-worker"
        assert worker.queue_name == "delete"
        assert worker.running is False
        assert worker.redis_conn is None

    def test_worker_custom_initialization(self):
        """Test worker initializes with custom parameters."""
        worker = CleanerWorker(
            name="test-cleaner",
            queue_name="delete"
        )

        assert worker.name == "test-cleaner"
        assert worker.queue_name == "delete"
        assert worker.running is False
        assert worker.redis_conn is None

    def test_worker_redis_connection_error(self):
        """Test worker handles Redis connection errors."""
        worker = CleanerWorker()

        with patch('redis.Redis') as mock_redis:
            mock_redis.return_value.ping.side_effect = Exception("Connection refused")

            with pytest.raises(Exception):
                worker.start()

            assert worker.running is False

    def test_worker_stop(self):
        """Test worker can be stopped gracefully."""
        worker = CleanerWorker()
        worker.redis_conn = MagicMock()

        worker.stop()

        worker.redis_conn.close.assert_called_once()
        assert worker.running is False

    def test_worker_stop_with_errors(self):
        """Test worker stop handles errors gracefully."""
        worker = CleanerWorker()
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

        worker = CleanerWorker()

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
