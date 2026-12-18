"""Configuration management with validation."""
from enum import Enum

from pydantic import ConfigDict, Field, field_validator
from pydantic_settings import BaseSettings

from common.config import JobSettings, NatsSettings
from common.worker.config import WorkerSettings
import common.worker as common_worker


class Settings(common_worker.config.Settings):
    diarization_model_path: str = Field(default="./speaker-diarization-community-1", description="Pyannote model path")
    diarization_device: str = Field(default="cpu", description="Device to run diarization model on")