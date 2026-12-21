# Diarization worker

Run the NATS integration tests from this directory:

```sh
uv run --extra dev pytest tests/test_diarization_worker.py -v
```

The tests mock model inference and use a real NATS server. The first run downloads
the pinned server release automatically; no separate server installation is needed.
