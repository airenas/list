"""Custom exceptions."""


class TranscriberException(Exception):
    """Base exception for transcriber."""

    def __init__(self, message: str, error_code: str = "INTERNAL_ERROR"):
        """Initialize exception."""
        self.message = message
        self.error_code = error_code
        super().__init__(self.message)


class JobNotFoundError(TranscriberException):
    """Raised when job is not found."""

    def __init__(self, job_id: str):
        """Initialize exception."""
        super().__init__(f"Job not found: {job_id}", "JOB_NOT_FOUND")


class InvalidFileError(TranscriberException):
    """Raised when file is invalid."""

    def __init__(self, reason: str):
        """Initialize exception."""
        super().__init__(f"Invalid file: {reason}", "INVALID_FILE")


class FileTooLargeError(TranscriberException):
    """Raised when file exceeds max size."""

    def __init__(self, file_size: int, max_size: int):
        """Initialize exception."""
        super().__init__(
            f"File size {file_size} exceeds maximum {max_size}",
            "FILE_TOO_LARGE",
        )


class UnsupportedFormatError(TranscriberException):
    """Raised when audio format is not supported."""

    def __init__(self, file_extension: str):
        """Initialize exception."""
        super().__init__(
            f"Unsupported audio format: {file_extension}",
            "UNSUPPORTED_FORMAT",
        )


class RedisConnectionError(TranscriberException):
    """Raised when Redis connection fails."""

    def __init__(self, reason: str):
        """Initialize exception."""
        super().__init__(f"Redis connection error: {reason}", "REDIS_ERROR")


class JobProcessingError(TranscriberException):
    """Raised when job processing fails."""

    def __init__(self, job_id: str, reason: str):
        """Initialize exception."""
        super().__init__(
            f"Job {job_id} processing failed: {reason}", "PROCESSING_ERROR"
        )
