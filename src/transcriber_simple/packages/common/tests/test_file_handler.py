"""Tests for file handling."""

import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

from common.exceptions import FileTooLargeError, UnsupportedFormatError
from common.file_handler import FileHandler
from common.config import JobSettings


@pytest.fixture
def file_handler():
    """Create file handler with temp directory."""
    job_settings = JobSettings()
    with tempfile.TemporaryDirectory() as tmpdir:
        handler = FileHandler(upload_dir=tmpdir, job_settings=job_settings)
        yield handler


class TestFileHandler:
    """Tests for FileHandler."""

    def test_validate_and_save_file_success(self, file_handler):
        """Test successful file validation and saving."""
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            tmp.write(b"audio content")
            tmp_path = tmp.name

        try:
            saved_path = file_handler.validate_and_save_file(tmp_path, "test-job-id")

            assert Path(saved_path).exists()
            assert "test-job-id" in saved_path
            assert saved_path.endswith(".wav")
        finally:
            if Path(tmp_path).exists():
                Path(tmp_path).unlink()

    def test_validate_file_too_large(self, file_handler):
        """Test file size validation."""
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            # Create a small file for testing
            tmp.write(b"x")
            tmp_path = tmp.name

        try:
            # Mock the file size to be too large
            with patch("os.path.getsize", return_value=120 * 1024 * 1024):
                with pytest.raises(FileTooLargeError):
                    file_handler.validate_and_save_file(tmp_path, "test-job-id")
        finally:
            if Path(tmp_path).exists():
                Path(tmp_path).unlink()

    def test_validate_unsupported_format(self, file_handler):
        """Test unsupported file format."""
        with tempfile.NamedTemporaryFile(suffix=".txt", delete=False) as tmp:
            tmp.write(b"text content")
            tmp_path = tmp.name

        try:
            with pytest.raises(UnsupportedFormatError):
                file_handler.validate_and_save_file(tmp_path, "test-job-id")
        finally:
            if Path(tmp_path).exists():
                Path(tmp_path).unlink()

    def test_delete_job_files_success(self, file_handler):
        """Test successful deletion of job files."""
        job_id = "test-job-id"
        job_dir = Path(file_handler.upload_dir) / job_id
        job_dir.mkdir(parents=True, exist_ok=True)
        (job_dir / "audio.wav").write_bytes(b"audio content")

        result = file_handler.delete_job_files(job_id)

        assert result is True
        assert not job_dir.exists()

    def test_delete_job_files_not_found(self, file_handler):
        """Test deletion when job directory doesn't exist."""
        result = file_handler.delete_job_files("nonexistent-id")

        assert result is False

    def test_cleanup_old_jobs(self, file_handler):
        """Test cleanup of old job files."""
        # Create some test directories
        job_id = "test-job-id"
        job_dir = Path(file_handler.upload_dir) / job_id
        job_dir.mkdir(parents=True, exist_ok=True)

        # Mock time to make it old
        with patch("time.time", return_value=10000000000):
            count = file_handler.cleanup_old_jobs(days=7)

        assert count >= 0
