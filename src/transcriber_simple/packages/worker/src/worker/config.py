"""Configuration management with validation."""

import os
from pathlib import Path
from typing import Optional
from pydantic import Field, field_validator, ConfigDict
from pydantic_settings import BaseSettings
from dotenv import load_dotenv

# Find .env file relative to this config file
CONFIG_DIR = Path(__file__).parent.parent.parent
ENV_FILE = CONFIG_DIR / ".env"

# Load .env file explicitly
load_dotenv(ENV_FILE)


class RedisSettings(BaseSettings):
    """Redis configuration."""

    host: str = Field(default="localhost", description="Redis host")
    port: int = Field(default=6379, description="Redis port")
    db: int = Field(default=0, description="Redis database number")
    password: Optional[str] = Field(default=None, description="Redis password")
    socket_timeout: int = Field(default=5, description="Socket timeout in seconds")
    socket_connect_timeout: int = Field(
        default=5, description="Socket connection timeout in seconds"
    )
    socket_keepalive: bool = Field(default=True, description="Enable TCP keepalive")
    socket_keepalive_options: Optional[dict] = Field(
        default=None, description="Socket keepalive options"
    )
    max_connections: int = Field(default=50, description="Max connections in pool")

    @property
    def url(self) -> str:
        """Build Redis URL."""
        auth = f":{self.password}@" if self.password else ""
        return f"redis://{auth}{self.host}:{self.port}/{self.db}"

    model_config = ConfigDict(env_prefix="REDIS_", extra="ignore")


class ServerSettings(BaseSettings):
    """Server configuration."""

    host: str = Field(default="0.0.0.0", description="Server host")
    port: int = Field(default=8000, description="Server port")
    path_prefix: str = Field(default="/tr01", description="API path prefix")
    reload: bool = Field(default=False, description="Enable auto-reload")
    workers: int = Field(default=4, description="Number of worker processes")
    log_level: str = Field(default="info", description="Logging level")

    @field_validator("log_level")
    @classmethod
    def validate_log_level(cls, v: str) -> str:
        """Validate log level."""
        valid_levels = {"debug", "info", "warning", "error", "critical"}
        if v.lower() not in valid_levels:
            raise ValueError(f"Invalid log level: {v}")
        return v.lower()

    model_config = ConfigDict(env_prefix="SERVER_", extra="ignore")


class JobSettings(BaseSettings):
    """Job configuration."""

    timeout: int = Field(default=3600, description="Job timeout in seconds")
    result_ttl: int = Field(default=86400, description="Result TTL in seconds (24h)")
    failure_ttl: int = Field(default=259200, description="Failure TTL in seconds (72h)")
    max_retries: int = Field(default=3, description="Max retry attempts")
    retry_delay: int = Field(default=60, description="Retry delay in seconds")
    max_file_size: int = Field(
        default=100000000, description="Max file size in bytes (100MB)"
    )
    allowed_extensions: set[str] = Field(
        default={"wav", "mp3", "m4a", "ogg", "wma", "webm"},
        description="Allowed audio file extensions",
    )

    model_config = ConfigDict(env_prefix="JOB_", extra="ignore")


class Settings(BaseSettings):
    """Application settings."""

    env: str = Field(default="development", description="Environment")
    debug: bool = Field(default=False, description="Debug mode")
    upload_dir: str = Field(default="./uploads", description="Upload directory")

    server: ServerSettings = Field(default_factory=ServerSettings)
    redis: RedisSettings = Field(default_factory=RedisSettings)
    job: JobSettings = Field(default_factory=JobSettings)

    @field_validator("env")
    @classmethod
    def validate_env(cls, v: str) -> str:
        """Validate environment."""
        valid_envs = {"development", "staging", "production"}
        if v.lower() not in valid_envs:
            raise ValueError(f"Invalid environment: {v}")
        return v.lower()

    model_config = ConfigDict(
        env_file=str(ENV_FILE),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    def model_post_init(self, __context) -> None:
        """Post initialization hook."""
        os.makedirs(self.upload_dir, exist_ok=True)


settings = Settings()
