"""Worker package for transcriber service."""

from worker.transcription.transcriber import TranscriberBase
from worker.transcriber_worker import TranscriberWorker


def __getattr__(name: str):
    if name == "WorkerApp":
        from worker.app import WorkerApp

        return WorkerApp
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "TranscriberBase",
    "TranscriberWorker",
]
