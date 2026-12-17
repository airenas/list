"""Configuration management with validation."""
from enum import Enum

from pydantic import ConfigDict, Field, field_validator
from pydantic_settings import BaseSettings

from common.config import JobSettings, NatsSettings


class WorkerName(str, Enum):
    """Job queue enumeration."""

    START = "start-worker"
    CONVERT = "convert-worker"
    TRANSCRIBER = "transcriber-worker"
    DIARIZE = "diarization-worker"
    RESULT_MAKE = "result-make-worker"


class WorkerSettings(BaseSettings):
    """Worker configuration."""

    model_path: str = Field(default="./zipformer", description="Model path")
    log_level: str = Field(default="info", description="Logging level")
    workers: int = Field(default=2, description="Number of worker processes")
    torch_threads: int = Field(default=6, description="Number of threads for Torch")
    max_redeliver: int = Field(
        default=4, description="Max redelivery attempts for NATS"
    )
    retry_delay: int = Field(default=15, description="Retry delay in seconds for NATS")
    enabled: list[WorkerName] = Field(
        default=[WorkerName.START, WorkerName.TRANSCRIBER, WorkerName.DIARIZE, WorkerName.RESULT_MAKE, WorkerName.CONVERT],
        description="List of enabled workers",
    )

    @field_validator("log_level")
    @classmethod
    def validate_log_level(cls, v: str) -> str:
        """Validate log level."""
        valid_levels = {"debug", "info", "warning", "error", "critical"}
        if v.lower() not in valid_levels:
            raise ValueError(f"Invalid log level: {v}")
        return v.lower()

    model_config = ConfigDict(env_prefix="WORKER_", extra="ignore")


class Settings(BaseSettings):
    worker: WorkerSettings = Field(default_factory=WorkerSettings)
    job: JobSettings = Field(default_factory=JobSettings)
    nats: NatsSettings = Field(default_factory=NatsSettings)
