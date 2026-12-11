"""Configuration management with validation."""

from typing import Optional

from pydantic import Field, ConfigDict
from pydantic_settings import BaseSettings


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
        default={"wav", "mp3", "m4a", "ogg", "wma", "webm"},
        description="Allowed audio file extensions",
    )

    model_config = ConfigDict(env_prefix="JOB_", extra="ignore")
