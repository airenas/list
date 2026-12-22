"""Configuration management with validation."""

from enum import Enum

from pydantic import ConfigDict, Field, field_validator
from pydantic_settings import BaseSettings

from common.config import NatsSettings


class WorkerName(str, Enum):
    """Job queue enumeration."""

    START = "start-worker"
    CONVERT = "convert-worker"
    TRANSCRIBER = "transcriber-worker"
    DIARIZE = "diarization-worker"
    RESULT_MAKE = "result-make-worker"
    ADVISORY = "advisory-worker"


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
    invnorm_url: str | None = Field(
        default=None, description="Number normalization service endpoint URL"
    )
    min_audio_length: float = Field(
        default=0.1, description="Minimum audio length in seconds"
    )
    max_audio_length: float = Field(
        default=2 * 60 * 60, description="Maximum audio length in seconds"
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
    nats: NatsSettings = Field(default_factory=NatsSettings)
