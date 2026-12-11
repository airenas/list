"""Worker package for transcriber service."""

from worker.cleaner_worker import CleanerWorker
from worker.transcriber import TranscriberBase
from worker.transcriber_worker import TranscriberWorker


def __getattr__(name: str):
    if name == "WorkerApp":
        from worker.app import WorkerApp

        return WorkerApp
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "CleanerWorker",
    "TranscriberBase",
    "TranscriberWorker",
    "WorkerApp",
]
