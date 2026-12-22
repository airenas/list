"""Data models for the transcriber API."""

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field, field_validator

AUDIO_16k_NAME = "audio.16k.wav"


class ParamNames(str, Enum):
    NUMBER_OF_SPEAKERS = "number_of_speakers"
    RECOGNIZER = "recognizer"


class Results(str, Enum):
    """Results enumeration."""

    RESULT_TXT = "result.txt"
    RESULT_FINAL_TXT = "resultFinal.txt"
    LATTICE_RESULT = "lat.restored.txt"
    TRANSCRIPTION_JSON = "transcription.json"
    DIARIZATION_RTTM = "diarization.rttm"
    DURATION_TXT = "duration.txt"


class KVKeys(str, Enum):
    """Key-Value store keys enumeration."""

    JOB = "job"
    RESULT_READY = "result-ready"


class JobStatus(str, Enum):
    """Job status enumeration."""

    NOT_FOUND = "NOT_FOUND"
    UPLOADED = "UPLOADED"
    TR_AUDIO_CONVERT = "AudioConvert"
    TR_DIARIZATION = "Diarization"
    TR_TRANSCRIPTION = "Transcription"
    TR_RESULT_MAKE = "ResultMake"
    COMPLETED = "COMPLETED"
    SERVICE_ERROR = "SERVICE_ERROR"


class QueueName(str, Enum):
    """Job queue enumeration."""

    START = "jobs.start"
    CONVERT = "jobs.convert"
    DIARIZE = "jobs.diarize"
    TRANSCRIBE = "jobs.transcribe"
    RESULT_MAKE = "jobs.result_make"

    @classmethod
    def all(cls) -> list[str]:
        """Return all queue names."""
        res = [cls.TRANSCRIBE, cls.START, cls.DIARIZE, cls.RESULT_MAKE, cls.CONVERT]
        return [v.value for v in res]


class StreamName(str, Enum):
    JOBS = "JOBS"
    ADVISORIES = "ADVISORIES"


class ErrorCode(str, Enum):
    """Error code enumeration."""

    NOT_FOUND = "NOT_FOUND"
    SERVICE_ERROR = "SERVICE_ERROR"
    WRONG_FORMAT = "WRONG_FORMAT"
    TOO_SHORT_AUDIO = "TOO_SHORT_AUDIO"
    TOO_LONG_AUDIO = "TOO_LONG_AUDIO"


class TranscriptionJob(BaseModel):
    """Transcription job model."""

    id: str = Field(..., description="Unique job identifier")
    status: JobStatus = Field(..., description="Current job status")
    started_at: datetime | None = Field(None, description="Job start timestamp")
    status_at: datetime | None = Field(None, description="Job status timestamp")
    progress: int | None = Field(None, description="Progress percentage")
    text: str | None = Field(None, description="Transcription result")
    # lattice_result: Optional[str] = Field(
    #     None, description="Transcription lattice result"
    # )
    available_results: list[str] | None = Field(
        None, description="Available results files"
    )
    error: str | None = Field(None, description="Error message if job failed")
    error_code: ErrorCode | None = Field(None, description="Error code if job failed")
    file: str | None = Field(None, description="Uploaded audio file name")
    metadata: dict | None = Field(None, description="Additional metadata for the job")
    params: dict | None = Field(None, description="Job parameters")
    retry_count: int | None = Field(None, description="Number of retries attempted")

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
