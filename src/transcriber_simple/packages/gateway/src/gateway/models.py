"""Data models for the transcriber API."""

from typing import Optional
from pydantic import BaseModel, Field, field_validator


class UploadResponse(BaseModel):
    """Response for file upload."""

    id: str = Field(..., description="Job ID for tracking")
    message: Optional[str] = Field(None, description="Error message")

    model_config = {
        "json_schema_extra": {
            "examples": [
                {
                    "id": "550e8400-e29b-41d4-a716-446655440000",
                    "message": "Unknown parameter",
                }
            ]
        }
    }


class StatusResponse(BaseModel):
    """Response for status check."""

    id: str = Field(..., description="Job ID")
    text: Optional[str] = Field(None, description="Transcribed text")
    completed: bool = Field(..., description="Completion status")
    errorCode: Optional[str] = Field(None, description="Error code")
    error: Optional[str] = Field(None, description="Error message")
    status: str = Field(..., description="Current job status")
    audioReady: bool = Field(..., description="Audio ready status")
    avResults: Optional[list[str]] = Field(None, description="Available results")
    recognizedText: Optional[str] = Field(None, description="Recognized text")
    progress: int = Field(
        0, ge=0, le=100, description="Progress percentage"
    )

    model_config = {
        "json_schema_extra": {
            "examples": [
                {
                    "id": "550e8400-e29b-41d4-a716-446655440000",
                    "text": None,
                    "completed": False,
                    "errorCode": None,
                    "status": "processing",
                    "error": None,
                    "audioReady": False,
                    "avResults": [],
                    "recognizedText": None,
                    "progress": 45,
                }
            ]
        }
    }


class ResultResponse(BaseModel):
    """Response for result retrieval."""

    job_id: str = Field(..., description="Job ID")
    status: str = Field(..., description="Job status")
    result: Optional[str] = Field(None, description="Transcription result")
    error: Optional[str] = Field(None, description="Error message")

    model_config = {
        "json_schema_extra": {
            "examples": [
                {
                    "job_id": "550e8400-e29b-41d4-a716-446655440000",
                    "status": "completed",
                    "result": "This is the transcribed text from the audio file.",
                    "error": None,
                }
            ]
        }
    }


class CleanResponse(BaseModel):
    """Response for cleanup operation."""

    message: str = Field(..., description="Response message")
    cleaned_count: int = Field(..., description="Number of cleaned jobs")

    model_config = {
        "json_schema_extra": {
            "examples": [
                {
                    "message": "Cleaned 42 completed jobs.",
                    "cleaned_count": 42,
                }
            ]
        }
    }


class ErrorResponse(BaseModel):
    """Standard error response."""

    detail: str = Field(..., description="Error detail message")
    error_code: Optional[str] = Field(None, description="Error code")

    model_config = {
        "json_schema_extra": {
            "examples": [
                {
                    "detail": "Job not found",
                    "error_code": "JOB_NOT_FOUND",
                }
            ]
        }
    }
