# Transcriber Simple - ASR Transcriber with REST API

Production-grade Automatic Speech Recognition (ASR) transcriber with REST API and Redis-based job queue for asynchronous processing.

## Features

- **REST API** with modern FastAPI framework
- **Asynchronous job processing** using Redis and RQ (Python-RQ)
- **Job management** with status tracking and result caching
- **File upload handling** with validation and cleanup
- **Structured logging** using structlog
- **Error handling** with custom exceptions
- **Connection pooling** for Redis
- **Health checks** and monitoring endpoints
- **Production-ready** with proper configuration management

## Architecture

### Components

1. **API Server** (`api.py`) - FastAPI REST API handling HTTP requests
2. **Job Manager** (`job_queue.py`) - Redis-based job queue management
3. **Worker** (`worker.py`) - Background job processor
4. **File Handler** (`file_handler.py`) - File upload/validation/cleanup
5. **Transcriber** (`transcriber.py`) - ASR transcription engine (placeholder)

### Request Flow

```
1. User uploads audio file → API receives file
2. File validation and saving
3. Job created in Redis
4. Job enqueued for processing
5. Worker picks up job and processes
6. Result stored in Redis
7. User checks status/result via API
```

## REST API Endpoints

### Upload Audio File
```
POST /tr01/transcriber/upload
Content-Type: multipart/form-data

Response: 202 Accepted
{
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "status": "queued",
  "message": "File uploaded successfully. Job queued for processing."
}
```

### Check Job Status
```
GET /tr01/status.service?job_id={job_id}

Response: 200 OK
{
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "status": "processing",
  "created_at": "2024-01-01T12:00:00Z",
  "started_at": "2024-01-01T12:00:05Z",
  "completed_at": null,
  "progress": 50.0
}
```

### Get Transcription Result
```
GET /tr01/result.service?job_id={job_id}

Response: 200 OK
{
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "status": "completed",
  "result": "This is the transcribed text from the audio file.",
  "error": null
}
```

### Clean Up Jobs
```
DELETE /tr01/clean.service?status={status}

Response: 200 OK
{
  "message": "Cleaned 42 completed jobs.",
  "cleaned_count": 42
}
```

### Health Check
```
GET /health

Response: 200 OK
{
  "status": "healthy",
  "redis": "connected"
}
```

## Configuration

Configuration is managed through environment variables or `.env` file.

### Environment Variables

**Server Configuration**
- `SERVER_HOST` (default: `0.0.0.0`) - Server host
- `SERVER_PORT` (default: `8000`) - Server port
- `SERVER_RELOAD` (default: `false`) - Enable auto-reload
- `SERVER_WORKERS` (default: `4`) - Number of worker processes
- `SERVER_LOG_LEVEL` (default: `info`) - Logging level

**Redis Configuration**
- `REDIS_HOST` (default: `localhost`) - Redis host
- `REDIS_PORT` (default: `6379`) - Redis port
- `REDIS_DB` (default: `0`) - Redis database number
- `REDIS_PASSWORD` - Redis password (optional)
- `REDIS_SOCKET_TIMEOUT` (default: `5`) - Socket timeout
- `REDIS_SOCKET_CONNECT_TIMEOUT` (default: `5`) - Connection timeout
- `REDIS_MAX_CONNECTIONS` (default: `50`) - Max connections in pool

**Job Configuration**
- `JOB_TIMEOUT` (default: `3600`) - Job timeout in seconds
- `JOB_RESULT_TTL` (default: `259200`) - Job record TTL in seconds (72 hours from creation; updates do not extend it)
- `JOB_FAILURE_TTL` (default: `259200`) - Failure TTL (72 hours)
- `JOB_MAX_RETRIES` (default: `3`) - Max retry attempts
- `JOB_RETRY_DELAY` (default: `60`) - Retry delay
- `JOB_MAX_FILE_SIZE` (default: `524288000`) - Max file size (500MB)

The cleaner checks hourly for upload directories whose modification time is at
least three days old and removes them, including directories for active jobs.
It also removes queue entries for expired jobs. Cleanup resumes when the worker
is running again, so deletion can be delayed by an outage. Existing
`JOB_RESULT_TTL` overrides must be updated separately.

## Installation

```bash
# Clone repository
cd /home/airenas/projects/list/src/transcriber_simple

# Install dependencies
pip install -e .

# Install development dependencies
pip install -e ".[dev]"
```

## Running

### Start API Server
```bash
transcriber-api
```

or

```bash
python -m transcriber_simple.app
```

### Start Worker
```bash
transcriber-worker
```

or

```bash
python -m transcriber_simple.worker
```

### Docker

```bash
# Build API image
docker build -t transcriber-api -f Dockerfile.api .

# Build Worker image
docker build -t transcriber-worker -f Dockerfile.worker .

# Run with Docker Compose
docker-compose up
```

## Development

### Running Tests
```bash
pytest tests/ -v --cov=src/transcriber_simple
```

### Running Linting
```bash
ruff check src/transcriber_simple tests/
black src/transcriber_simple tests/
mypy src/transcriber_simple
```

### Code Quality
```bash
# Format code
black src/transcriber_simple tests/

# Check formatting
black --check src/transcriber_simple tests/

# Type checking
mypy src/transcriber_simple
```

## Error Handling

The API returns structured error responses:

```json
{
  "detail": "File size 600000000 exceeds maximum 524288000",
  "error_code": "FILE_TOO_LARGE"
}
```

### Common Error Codes

- `JOB_NOT_FOUND` - Job ID not found
- `INVALID_FILE` - File validation failed
- `FILE_TOO_LARGE` - File exceeds max size
- `UNSUPPORTED_FORMAT` - Audio format not supported
- `REDIS_ERROR` - Redis connection error
- `PROCESSING_ERROR` - Transcription processing failed

## Logging

Structured logging with structlog provides detailed operational insights:

```
event='job_created' job_id='550e8400-e29b-41d4-a716-446655440000' file_path='/uploads/audio.wav'
event='job_enqueued' job_id='550e8400-e29b-41d4-a716-446655440000' rq_job_id='...'
event='transcription_completed' job_id='550e8400-e29b-41d4-a716-446655440000'
```

## Performance Considerations

1. **Connection Pooling** - Redis connection pool configured with max connections
2. **Job Timeout** - 1 hour default timeout for transcription jobs
3. **Result TTL** - 24-hour default TTL for job results
4. **Retry Logic** - Exponential backoff for failed Redis operations
5. **File Cleanup** - Automatic cleanup of old job files

## Future Enhancements

- [ ] Integration with actual ASR models (Whisper, Kaldi, DeepSpeech)
- [ ] Streaming transcription support
- [ ] Multiple audio format support
- [ ] Real-time progress updates via WebSocket
- [ ] Database persistence layer
- [ ] Authentication and authorization
- [ ] Rate limiting and quota management
- [ ] Metrics and monitoring dashboard

## License

MIT
