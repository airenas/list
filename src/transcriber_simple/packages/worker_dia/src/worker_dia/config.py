"""Configuration management with validation."""

import common.worker as common_worker
from pydantic import Field


class Settings(common_worker.config.Settings):
    diarization_model_path: str = Field(
        default="./speaker-diarization-community-1", description="Pyannote model path"
    )
    diarization_device: str = Field(
        default="cpu", description="Device to run diarization model on"
    )
