"""Configuration management with validation."""

from common.config import NatsSettings
from pydantic import ConfigDict, Field, field_validator
from pydantic_settings import BaseSettings


class ServerSettings(BaseSettings):
    """Server configuration."""

    host: str = Field(default="0.0.0.0", description="Server host")
    port: int = Field(default=8000, description="Server port")
    path_prefix: str = Field(default="/tr01", description="API path prefix")
    reload: bool = Field(default=False, description="Enable auto-reload")
    workers: int = Field(default=2, description="Number of worker processes")
    log_level: str = Field(default="info", description="Logging level")
    max_file_size: int = Field(
        default=100000000, description="Max file size in bytes (100MB)"
    )
    allowed_extensions: set[str] = Field(
        default={
            ".wav",
            ".mp3",
            ".m4a",
            ".ogg",
            ".wma",
            ".webm",
            ".flac",
            ".aac",
            ".opus",
            ".mp4",
        },
        description="Allowed audio file extensions",
    )

    @field_validator("log_level")
    @classmethod
    def validate_log_level(cls, v: str) -> str:
        """Validate log level."""
        valid_levels = {"debug", "info", "warning", "error", "critical"}
        if v.lower() not in valid_levels:
            raise ValueError(f"Invalid log level: {v}")
        return v.lower()

    model_config = ConfigDict(env_prefix="SERVER_", extra="ignore")


class Settings(BaseSettings):
    """Application settings."""

    server: ServerSettings = Field(default_factory=ServerSettings)
    nats: NatsSettings = Field(default_factory=NatsSettings)
