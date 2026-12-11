"""Tests for file handling."""

import os
import shutil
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
        """Only directories at least three days old should be removed."""
        now = 1_000_000
        old = file_handler.upload_dir / "old"
        boundary = file_handler.upload_dir / "boundary"
        recent = file_handler.upload_dir / "recent"
        for directory in (old, boundary, recent):
            directory.mkdir()
            (directory / "audio.wav").write_bytes(b"audio")
        for directory, age in ((old, 259201), (boundary, 259200), (recent, 259199)):
            os.utime(directory, (now - age, now - age))
        regular_file = file_handler.upload_dir / "unrelated.txt"
        regular_file.write_text("untouched")
        link = file_handler.upload_dir / "link"
        link.symlink_to(recent, target_is_directory=True)

        with patch("time.time", return_value=now):
            count = file_handler.cleanup_old_jobs(days=3)

        assert count == 2
        assert not old.exists()
        assert not boundary.exists()
        assert recent.exists()
        assert regular_file.exists()
        assert link.is_symlink()

    def test_cleanup_continues_after_directory_error(self, file_handler):
        old = file_handler.upload_dir / "old"
        other = file_handler.upload_dir / "other"
        old.mkdir()
        other.mkdir()
        remove_tree = shutil.rmtree

        def remove_directory(path):
            if path == old:
                raise PermissionError("denied")
            remove_tree(path)

        with (
            patch("time.time", return_value=10_000_000_000),
            patch("common.file_handler.shutil.rmtree", side_effect=remove_directory),
            patch("common.logging_config.get_logger") as get_logger,
        ):
            assert file_handler.cleanup_old_jobs(days=3) == 1

        assert old.exists()
        assert not other.exists()
        get_logger.return_value.error.assert_called_once()
