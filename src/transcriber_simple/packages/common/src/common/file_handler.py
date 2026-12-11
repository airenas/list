"""File handling and validation utilities."""

import os
import shutil
from pathlib import Path

from common.config import JobSettings
from common.exceptions import (
    InvalidFileError,
    FileTooLargeError,
    UnsupportedFormatError,
)
from common.logging_config import LoggerMixin


class FileHandler(LoggerMixin):
    """Handles file operations and validation."""

    def __init__(self, upload_dir: str, job_settings: JobSettings):
        """Initialize file handler.

        Args:
            upload_dir: Upload directory path
            job_settings: Job configuration with size limits
        """
        self.logger.info(
            "cfg",
            upload_dir=upload_dir,
        )
        self.upload_dir = Path(upload_dir)
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        self.job_settings = job_settings
        self.chunk_size = 8192  # 8KB chunks

    @staticmethod
    def _extract_filename(file_path: str) -> str:
        """Extract just filename without directory path.

        Args:
            file_path: File path that may include directory components

        Returns:
            Just the filename without path
        """
        return Path(file_path).name

    async def save_file_stream(self, file, job_id: str, filename: str) -> str:
        """Stream file to disk without loading into memory.

        Args:
            fikey *le: UploadFile object (async file-like object)
            job_id: Job ID for organizing files
            filename: Original filename (will extract just the name part)

        Returns:
            Saved file path

        Raises:
            InvalidFileError: If file is invalid
            FileTooLargeError: If file exceeds max size
            UnsupportedFormatError: If format not supported
        """
        try:
            # Extract just filename (remove any directory components)
            clean_filename = self._extract_filename(filename or "audio")
            file_ext = Path(clean_filename).suffix.lstrip(".").lower()

            # Validate format before saving
            if file_ext not in self.job_settings.allowed_extensions:
                raise UnsupportedFormatError(file_ext)

            # Create job directory
            job_dir = self.upload_dir / job_id
            job_dir.mkdir(parents=True, exist_ok=True)

            # Save with original filename in job directory
            saved_path = job_dir / clean_filename
            bytes_written = 0

            # Stream file chunks to disk
            try:
                from aiofiles import open as aopen
            except ImportError:
                raise ImportError(
                    "aiofiles is required for async file operations. Install with: pip install aiofiles"
                )

            async with aopen(str(saved_path), "wb") as f:
                while True:
                    chunk = await file.read(self.chunk_size)
                    if not chunk:
                        break

                    bytes_written += len(chunk)

                    # Check size limit while streaming
                    if bytes_written > self.job_settings.max_file_size:
                        saved_path.unlink()  # Delete partial file
                        raise FileTooLargeError(
                            bytes_written, self.job_settings.max_file_size
                        )

                    await f.write(chunk)

            self.logger.info(
                "file_saved_stream",
                job_id=job_id,
                filename=clean_filename,
                size=bytes_written,
                extension=file_ext,
                path=str(saved_path),
            )

            return str(saved_path)

        except (FileTooLargeError, UnsupportedFormatError):
            raise
        except Exception as e:
            self.logger.error("failed_to_save_file_stream", job_id=job_id, error=str(e))
            raise InvalidFileError(str(e))

    def validate_and_save_file(self, file_path: str, job_id: str) -> str:
        """Validate and save uploaded file (legacy method for temp files).

        Args:
            file_path: Temporary file path
            job_id: Job ID for organizing files

        Returns:
            Saved file path

        Raises:
            InvalidFileError: If file is invalid
            FileTooLargeError: If file exceeds max size
            UnsupportedFormatError: If format not supported
        """
        try:
            file_size = os.path.getsize(file_path)

            if file_size > self.job_settings.max_file_size:
                raise FileTooLargeError(file_size, self.job_settings.max_file_size)

            file_ext = Path(file_path).suffix.lstrip(".").lower()

            if file_ext not in self.job_settings.allowed_extensions:
                raise UnsupportedFormatError(file_ext)

            job_dir = self.upload_dir / job_id
            job_dir.mkdir(parents=True, exist_ok=True)

            saved_path = job_dir / f"audio.{file_ext}"
            shutil.move(file_path, str(saved_path))

            self.logger.info(
                "file_saved",
                job_id=job_id,
                size=file_size,
                extension=file_ext,
                path=str(saved_path),
            )

            return str(saved_path)
        except (InvalidFileError, FileTooLargeError, UnsupportedFormatError):
            raise
        except Exception as e:
            self.logger.error("failed_to_save_file", job_id=job_id, error=str(e))
            raise InvalidFileError(str(e))

    def delete_job_files(self, job_id: str) -> bool:
        """Delete all files associated with a job.

        Args:
            job_id: Job ID

        Returns:
            True if successful
        """
        try:
            if job_id.strip() == "":
                raise ValueError("Job ID cannot be None or empty")
            job_dir = self.upload_dir / job_id
            if job_dir.exists():
                files = [
                    str(p.relative_to(job_dir))
                    for p in job_dir.rglob("*")
                    if p.is_file()
                ]
                shutil.rmtree(job_dir)
                self.logger.info(
                    "deleted_job_files",
                    job_id=job_id,
                    dir=str(job_dir),
                    count=len(files),
                    files=files,
                )
                return True
            self.logger.warning(
                "job_files_dir_not_found",
                job_id=job_id,
                dir=str(job_dir.resolve()),
                upload_dir_exists=self.upload_dir.exists(),
                upload_dir_entries=sorted(p.name for p in self.upload_dir.iterdir())[
                    :20
                ],
            )
            return False
        except Exception as e:
            self.logger.error("failed_to_delete_job_files", job_id=job_id, error=str(e))
            return False

    def get_upload_file_path(self, job_id: str) -> Path:
        """Get path to uploaded audio file.

        Args:
            job_id: Job ID

        Returns:
            Path to audio file
        """
        job_dir = self.upload_dir / job_id
        # Look for first audio file in job directory
        if job_dir.exists():
            # Check common audio extensions
            for ext in self.job_settings.allowed_extensions:
                for file in job_dir.glob(f"*.{ext}"):
                    return file
        return job_dir / "audio.wav"

    def cleanup_old_jobs(self, days: int = 7) -> int:
        """Clean up old job files.

        Args:
            days: Days old to consider for cleanup

        Returns:
            Number of cleaned directories
        """
        import time

        cutoff_time = time.time() - (days * 86400)
        cleaned_count = 0

        for job_dir in self.upload_dir.iterdir():
            try:
                if (
                    not job_dir.is_symlink()
                    and job_dir.is_dir()
                    and job_dir.stat().st_mtime <= cutoff_time
                ):
                    shutil.rmtree(job_dir)
                    self.logger.info("deleted_old_job_files", path=str(job_dir))
                    cleaned_count += 1
            except FileNotFoundError:
                continue
            except OSError as e:
                self.logger.error(
                    "failed_to_cleanup_job_files", path=str(job_dir), error=str(e)
                )

        self.logger.info("cleaned_old_jobs", count=cleaned_count, days=days)
        return cleaned_count
