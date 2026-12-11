"""Tests for cleaner worker."""

from unittest.mock import MagicMock, patch

import pytest
from worker.cleaner_worker import CleanerWorker
from worker.config import Settings


class TestCleanerWorker:
    """Tests for CleanerWorker initialization and configuration."""

    def test_worker_initialization(self):
        """Test worker initializes with correct defaults."""
        worker = CleanerWorker(settings=Settings())

        assert worker.name == "cleaner-wrk"
        assert worker.queue_name == "delete"
        assert worker.running is False
        assert worker.redis_conn is None

    def test_worker_custom_initialization(self):
        """Test worker initializes with custom parameters."""
        worker = CleanerWorker(
            settings=Settings(),
            name="test-cleaner",
            queue_name="delete"
        )

        assert worker.name == "test-cleaner"
        assert worker.queue_name == "delete"
        assert worker.running is False
        assert worker.redis_conn is None

    def test_worker_redis_connection_error(self):
        """Test worker handles Redis connection errors."""
        worker = CleanerWorker(settings=Settings())

        with (
            patch('worker.base_worker.redis.Redis') as mock_redis,
            patch('worker.base_worker.time.sleep'),
            pytest.raises(RuntimeError, match="Connection refused"),
        ):
            mock_redis.return_value.ping.side_effect = RuntimeError("Connection refused")
            worker.start()

        assert mock_redis.call_count == 5
        assert worker.running is False

    def test_worker_stop(self):
        """Test worker can be stopped gracefully."""
        worker = CleanerWorker(settings=Settings())
        worker.redis_conn = MagicMock()

        worker.stop()

        worker.redis_conn.close.assert_called_once()
        assert worker.running is False

    def test_worker_stop_with_errors(self):
        """Test worker stop handles errors gracefully."""
        worker = CleanerWorker(settings=Settings())
        worker.redis_conn = MagicMock()
        worker.redis_conn.close.side_effect = Exception("Close failed")

        # Should not raise, just log the error
        worker.stop()

        assert worker.running is False

    def test_worker_start_connection(self):
        """Test worker establishes Redis connection on start."""
        worker = CleanerWorker(settings=Settings())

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
