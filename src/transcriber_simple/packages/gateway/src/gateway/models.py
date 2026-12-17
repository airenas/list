"""Data models for the transcriber API."""


from pydantic import BaseModel, Field


class UploadResponse(BaseModel):
    """Response for file upload."""

    id: str = Field(..., description="Job ID for tracking")
    message: str | None = Field(None, description="Error message")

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
    text: str | None = Field(None, description="Transcribed text")
    completed: bool = Field(..., description="Completion status")
    errorCode: str | None = Field(None, description="Error code")
    error: str | None = Field(None, description="Error message")
    status: str = Field(..., description="Current job status")
    audioReady: bool = Field(..., description="Audio ready status")
    avResults: list[str] | None = Field(None, description="Available results")
    recognizedText: str | None = Field(None, description="Recognized text")
    progress: int = Field(0, ge=0, le=100, description="Progress percentage")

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
    result: str | None = Field(None, description="Transcription result")
    error: str | None = Field(None, description="Error message")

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


class ErrorResponse(BaseModel):
    """Standard error response."""

    detail: str = Field(..., description="Error detail message")
    error_code: str | None = Field(None, description="Error code")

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
