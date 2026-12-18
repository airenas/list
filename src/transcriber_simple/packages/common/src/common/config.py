"""Configuration management with validation."""


from pydantic import ConfigDict, Field
from pydantic_settings import BaseSettings


class NatsSettings(BaseSettings):
    """NATS configuration."""

    url: str = Field(default="nats://localhost:4222", description="NATS URL")
    user: str | None = Field(default=None, description="NATS username")
    password: str | None = Field(default=None, description="NATS password")

    audio_bucket: str | None = Field(
        default="audio", description="NATS audio bucket"
    )
    results_bucket: str | None = Field(
        default="results", description="NATS results bucket"
    )
    jobs_bucket: str | None = Field(
        default="jobs", description="NATS KV jobs bucket"
    )
    ttl: int | None = Field(default=24 * 60 * 60, description="NATS audio TTL")

    model_config = ConfigDict(env_prefix="NATS_", extra="ignore")
