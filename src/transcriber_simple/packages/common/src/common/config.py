"""Configuration management with validation."""

from typing import Optional

from pydantic import Field, ConfigDict
from pydantic_settings import BaseSettings


class NatsSettings(BaseSettings):
    """NATS configuration."""

    url: str = Field(default="nats://localhost:4222", description="NATS URL")
    user: Optional[str] = Field(default=None, description="NATS username")
    password: Optional[str] = Field(default=None, description="NATS password")

    audio_bucket: Optional[str] = Field(default="audio", description="NATS audio bucket")
    results_bucket: Optional[str] = Field(default="results", description="NATS results bucket")
    jobs_bucket: Optional[str] = Field(default="jobs", description="NATS KV jobs bucket")
    ttl: Optional[int] = Field(default=24 * 60 * 60, description="NATS audio TTL")

    model_config = ConfigDict(env_prefix="NATS_", extra="ignore")


class JobSettings(BaseSettings):
    """Job configuration."""

    timeout: int = Field(default=3600, description="Job timeout in seconds")
    result_ttl: int = Field(
        default=259200, gt=0, description="Job retention in seconds (72h)"
    )
    failure_ttl: int = Field(default=259200, description="Failure TTL in seconds (72h)")
    max_retries: int = Field(default=3, description="Max retry attempts")
    retry_delay: int = Field(default=60, description="Retry delay in seconds")
    max_file_size: int = Field(
        default=100000000, description="Max file size in bytes (100MB)"
    )
    allowed_extensions: set[str] = Field(
        default={".wav", ".mp3", ".m4a", ".ogg", ".wma", ".webm"},
        description="Allowed audio file extensions",
    )

    model_config = ConfigDict(env_prefix="JOB_", extra="ignore")
