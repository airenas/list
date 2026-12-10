"""Configuration management with validation."""

from pydantic import Field, field_validator, ConfigDict
from pydantic_settings import BaseSettings

from common.config import RedisSettings, JobSettings


class WorkerSettings(BaseSettings):
    """Worker configuration."""
    model_path: str = Field(default="./zipformer", description="Model path")
    workers: int = Field(default=1, description="Number of worker processes")
    log_level: str = Field(default="info", description="Logging level")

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
    """Application settings."""

    env: str = Field(default="development", description="Environment")
    debug: bool = Field(default=False, description="Debug mode")
    upload_dir: str = Field(default="./uploads", description="Upload directory")

    worker: WorkerSettings = Field(default_factory=WorkerSettings)
    redis: RedisSettings = Field(default_factory=RedisSettings)
    job: JobSettings = Field(default_factory=JobSettings)
