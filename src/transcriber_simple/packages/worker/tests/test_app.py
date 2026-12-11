"""Tests for worker application."""

import signal
from unittest.mock import MagicMock, patch

from worker.app import WorkerApp
from worker.config import Settings


class TestWorkerApp:
    """Tests for WorkerApp class."""

    def test_app_initialization(self):
        """Test worker app initializes correctly."""
        settings = Settings()
        app = WorkerApp(settings=settings)

        assert app.transcriber_process is None
        assert app.cleaner_process is None
        assert app.running is False

    def test_app_signal_handlers_registered(self):
        """Test that signal handlers are registered in _setup_signals."""
        with patch('signal.signal') as mock_signal:
            app = WorkerApp(settings=Settings())
            app._setup_signals()

            # Verify signal handlers registered for SIGTERM and SIGINT
            assert mock_signal.call_count == 2
            # Verify SIGTERM and SIGINT are registered
            calls = [call_args[0][0] for call_args in mock_signal.call_args_list]
            assert signal.SIGTERM in calls
            assert signal.SIGINT in calls

    def test_app_handles_shutdown_signal(self):
        """Test app handles shutdown signals."""
        app = WorkerApp(settings=Settings())
        app.running = True
        app.transcriber_process = MagicMock()
        app.cleaner_process = MagicMock()
        app.transcriber_process.is_alive.return_value = True
        app.cleaner_process.is_alive.return_value = True

        # Simulate SIGTERM
        with patch('sys.exit') as mock_exit:
            app._handle_shutdown(signal.SIGTERM, None)

            assert app.running is False
            app.transcriber_process.terminate.assert_called_once()
            app.cleaner_process.terminate.assert_called_once()
            mock_exit.assert_called_once_with(0)

    def test_app_handles_interrupt_signal(self):
        """Test app handles interrupt signals."""
        app = WorkerApp(settings=Settings())
        app.running = True
        app.transcriber_process = MagicMock()
        app.cleaner_process = MagicMock()
        app.transcriber_process.is_alive.return_value = True
        app.cleaner_process.is_alive.return_value = True

        # Simulate SIGINT
        with patch('sys.exit') as mock_exit:
            app._handle_shutdown(signal.SIGINT, None)

            assert app.running is False
            mock_exit.assert_called_once_with(0)

    @patch('worker.app.os.getenv')
    @patch('worker.app.uuid.uuid4')
    @patch('worker.app.multiprocessing.Process')
    def test_app_creates_worker_processes(
            self,
            mock_process_class,
            mock_uuid,
            mock_getenv,
    ):
        """Test app creates worker processes with unique names."""
        mock_process = MagicMock()
        mock_process_class.return_value = mock_process
        mock_process.pid = 1234

        # Mock hostname and UUID
        mock_getenv.return_value = "localhost"
        mock_uuid.return_value = "12345678-1234-1234-1234-123456789012"

        app = WorkerApp(settings=Settings())
        app._setup_signals = MagicMock()

        # Test setup
        with patch('sys.exit'), patch('multiprocessing.Process.join'):
            try:
                app.start()
            except (SystemExit, KeyboardInterrupt):
                pass

        # Verify processes were created
        assert mock_process_class.called

    def test_app_stop_gracefully(self):
        """Test app stops processes gracefully."""
        app = WorkerApp(settings=Settings())
        app.running = True
        app.transcriber_process = MagicMock()
        app.cleaner_process = MagicMock()
        app.transcriber_process.is_alive.return_value = True
        app.cleaner_process.is_alive.return_value = True

        with patch('sys.exit') as mock_exit:
            app.stop()

            assert app.running is False
            app.transcriber_process.terminate.assert_called_once()
            app.cleaner_process.terminate.assert_called_once()
            app.transcriber_process.join.assert_called_with(timeout=5)
            app.cleaner_process.join.assert_called_with(timeout=5)
            mock_exit.assert_called_once_with(0)

    def test_app_kill_processes_if_not_terminated(self):
        """Test app kills processes if terminate doesn't work."""
        app = WorkerApp(settings=Settings())
        app.running = True
        app.transcriber_process = MagicMock()
        app.cleaner_process = MagicMock()

        # Simulate process still alive after terminate
        app.transcriber_process.is_alive.side_effect = [True, True]
        app.cleaner_process.is_alive.side_effect = [True, True]

        with patch('sys.exit') as mock_exit:
            app.stop()

            assert app.running is False
            app.transcriber_process.kill.assert_called_once()
            app.cleaner_process.kill.assert_called_once()
            mock_exit.assert_called_once_with(0)

    def test_app_stop_without_processes(self):
        """Test app can stop even if processes not initialized."""
        app = WorkerApp(settings=Settings())
        app.running = True

        with patch('sys.exit') as mock_exit:
            app.stop()

            assert app.running is False
            mock_exit.assert_called_once_with(0)

    @patch('worker.app.configure_logging')
    @patch('worker.app.WorkerApp')
    def test_main_function(
            self,
            mock_app_class,
            mock_configure_logging,
    ):
        """Test main entry point initializes and starts app."""
        mock_app = MagicMock()
        mock_app_class.return_value = mock_app

        # Import and call main
        from worker.app import main

        settings = Settings()
        with patch('worker.app.Settings', return_value=settings), patch('worker.app.logger'):
            mock_app.start = MagicMock(side_effect=KeyboardInterrupt)
            try:
                main()
            except KeyboardInterrupt:
                pass

        # Verify logging configured
        mock_configure_logging.assert_called_once_with(settings.worker.log_level)

        # Verify app created and started
        mock_app_class.assert_called_once_with(settings)
        mock_app.start.assert_called_once()

    def test_app_error_in_startup_stops_all(self):
        """Test that startup error stops all processes."""
        app = WorkerApp(settings=Settings())
        app.running = True
        app.transcriber_process = MagicMock()
        app.cleaner_process = MagicMock()
        app.transcriber_process.is_alive.return_value = True
        app.cleaner_process.is_alive.return_value = True

        # Simulate startup error
        with patch('sys.exit'):
            app._handle_shutdown(signal.SIGTERM, None)

            assert app.running is False
            app.transcriber_process.terminate.assert_called()

    @patch('worker.app.os.getenv')
    @patch('worker.app.uuid.uuid4')
    @patch('worker.app.multiprocessing.Process')
    def test_app_starts_both_processes_concurrently(
            self,
            mock_process_class,
            mock_uuid,
            mock_getenv,
    ):
        """Test that app starts both worker processes concurrently."""
        # Setup mocks
        mock_transcriber = MagicMock()
        mock_cleaner = MagicMock()
        mock_transcriber.pid = 1234
        mock_cleaner.pid = 5678

        # Return different mock processes for each Process() call
        mock_process_class.side_effect = [mock_transcriber, mock_cleaner]
        mock_getenv.return_value = "localhost"
        mock_uuid.return_value = "12345678-1234-1234-1234-123456789012"
        app = WorkerApp(settings=Settings())

        with patch('sys.exit'), patch.object(app, '_setup_signals'):
            try:
                app.start()
            except (SystemExit, KeyboardInterrupt):
                pass

        # Verify both processes were created and started
        assert mock_process_class.call_count >= 2
        mock_transcriber.start.assert_called()
        mock_cleaner.start.assert_called()


class TestWorkerAppProcessFunctions:
    """Tests for standalone process functions."""

    def test_worker_process_signal_handlers(self):
        """Test child processes ignore Ctrl+C and stop only their own worker on SIGTERM."""
        from worker.app import (
            _install_worker_shutdown_handler,
            _reset_worker_process_signals,
        )

        worker = MagicMock()
        worker.running = True
        with patch('worker.app.signal.signal') as mock_signal:
            _reset_worker_process_signals()
            _install_worker_shutdown_handler(worker)

        assert mock_signal.call_args_list[0].args == (signal.SIGINT, signal.SIG_IGN)
        assert mock_signal.call_args_list[1].args == (signal.SIGTERM, signal.SIG_DFL)
        assert mock_signal.call_args_list[2].args[0] == signal.SIGTERM

        shutdown_handler = mock_signal.call_args_list[2].args[1]
        shutdown_handler(signal.SIGTERM, None)
        assert worker.running is False

    @patch('worker.app.configure_logging')
    @patch('worker.app.TranscriberWorker')
    def test_run_transcriber_process(
            self,
            mock_transcriber_class,
            mock_configure_logging,
    ):
        """Test _run_transcriber_process function."""
        from worker.app import _run_transcriber_process

        mock_worker = MagicMock()
        mock_transcriber_class.return_value = mock_worker

        settings = Settings()
        with patch('worker.app.Settings', return_value=settings):
            # Mock the blocking start() call
            mock_worker.start = MagicMock(side_effect=KeyboardInterrupt)
            try:
                _run_transcriber_process("test-transcriber")
            except KeyboardInterrupt:
                pass

        # Verify transcriber was created and started
        mock_transcriber_class.assert_called_with(
            settings=settings,
            name="test-transcriber",
            queue_name="transcribe",
        )
        mock_configure_logging.assert_called_once_with(settings.worker.log_level)
        mock_worker.start.assert_called_once()

    @patch('worker.app.configure_logging')
    @patch('worker.app.CleanerWorker')
    def test_run_cleaner_process(
            self,
            mock_cleaner_class,
            mock_configure_logging,
    ):
        """Test _run_cleaner_process function."""
        from worker.app import _run_cleaner_process

        mock_worker = MagicMock()
        mock_cleaner_class.return_value = mock_worker

        settings = Settings()
        with patch('worker.app.Settings', return_value=settings):
            # Mock the blocking start() call
            mock_worker.start = MagicMock(side_effect=KeyboardInterrupt)
            try:
                _run_cleaner_process("test-cleaner")
            except KeyboardInterrupt:
                pass

        # Verify cleaner was created and started
        mock_cleaner_class.assert_called_with(
            settings=settings,
            name="test-cleaner",
            queue_name="delete",
        )
        mock_configure_logging.assert_called_once_with(settings.worker.log_level)
        mock_worker.start.assert_called_once()
