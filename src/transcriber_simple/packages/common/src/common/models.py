"""Data models for the transcriber API."""

from datetime import datetime
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field, field_validator


class Results(str, Enum):
    """Results enumeration."""

    RESULT_TXT = "result.txt"
    RESULT_FINAL_TXT = "resultFinal.txt"
    LATTICE_RESULT = "lat.restored.txt"


class JobStatus(str, Enum):
    """Job status enumeration."""

    NOT_FOUND = "NOT_FOUND"
    UPLOADED = "UPLOADED"
    TR_TRANSCRIPTION = "Transcription"
    TR_RESULT_MAKE = "ResultMake"
    COMPLETED = "COMPLETED"
    SERVICE_ERROR = "SERVICE_ERROR"


class QueueName(str, Enum):
    """Job queue enumeration."""

    START = "jobs.start"
    # CLEAN = "jobs.clean"


class StreamName(str, Enum):
    JOBS = "JOBS"
    ADVISORIES = "ADVISORIES"


class ErrorCode(str, Enum):
    """Error code enumeration."""

    NOT_FOUND = "NOT_FOUND"
    SERVICE_ERROR = "SERVICE_ERROR"


class TranscriptionJob(BaseModel):
    """Transcription job model."""

    id: str = Field(..., description="Unique job identifier")
    status: JobStatus = Field(..., description="Current job status")
    started_at: Optional[datetime] = Field(None, description="Job start timestamp")
    status_at: Optional[datetime] = Field(None, description="Job status timestamp")
    progress: Optional[int] = Field(None, description="Progress percentage")
    text: Optional[str] = Field(None, description="Transcription result")
    # lattice_result: Optional[str] = Field(
    #     None, description="Transcription lattice result"
    # )
    available_results: Optional[list[str]] = Field(
        None, description="Available results files"
    )
    error: Optional[str] = Field(None, description="Error message if job failed")
    error_code: Optional[ErrorCode] = Field(
        None, description="Error code if job failed"
    )
    file: Optional[str] = Field(None, description="Uploaded audio file name")
    metadata: Optional[dict] = Field(
        None, description="Additional metadata for the job"
    )
    params: Optional[dict] = Field(None, description="Job parameters")
    retry_count: Optional[int] = Field(None, description="Number of retries attempted")

    @field_validator("id")
    @classmethod
    def validate_job_id(cls, v: str) -> str:
        """Validate job ID format."""
        if not v or len(v) == 0:
            raise ValueError("id cannot be empty")
        return v

    model_config = {
        "json_schema_extra": {
            "examples": [
                {
                    "id": "550e8400-e29b-41d4-a716-446655440000",
                    "status": "Working",
                    "created_at": "2024-01-01T12:00:00Z",
                    "started_at": "2024-01-01T12:00:05Z",
                    "completed_at": None,
                    "result": None,
                    "error": None,
                    "error_code": None,
                    "file": "/uploads/audio.wav",
                }
            ]
        }
    }
