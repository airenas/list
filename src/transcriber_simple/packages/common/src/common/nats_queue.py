"""File handling and validation utilities."""

import asyncio
import tempfile
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from nats.js.api import (
    ConsumerConfig,
    KeyValueConfig,
    ObjectMeta,
    ObjectStoreConfig,
    RetentionPolicy,
    StorageType,
    StreamConfig,
)
from nats.js.errors import (
    BucketNotFoundError,
    KeyNotFoundError,
    KeyWrongLastSequenceError,
    NoKeysError,
    NotFoundError,
    ObjectNotFoundError,
)
from nats.js.kv import KeyValue
from nats.js.object_store import ObjectStore

from common.config import NatsSettings
from common.exceptions import JobNotFoundError
from common.logging_config import LoggerMixin
from common.models import (
    AUDIO_16k_NAME,
    ErrorCode,
    JobStatus,
    KVKeys,
    QueueName,
    Results,
    StreamName,
    TranscriptionJob,
)

NATS_CONNECT_TIMEOUT = 5
ACK_WAIT = 90  # seconds to wait for ack before redelivery


def job_key(job_id):
    """Generate a key for storing job data in NATS KV.

    Args:
        job_id: Job ID

    Returns:
        Key string
    """
    return f"{job_id}/{KVKeys.JOB.value}"


class NatsQueue(LoggerMixin):
    """Handles file operations and validation."""

    def __init__(self, settings: NatsSettings):
        """Initialize file handler.

        Args:
            settings: NATS and job configuration settings
        """
        self.settings = settings
        self.nats = None
        self.js = None
        self.audio_store: ObjectStore | None = None
        self.results_store: ObjectStore | None = None
        self.jobs_kv: KeyValue | None = None

    async def startup(self) -> "NatsQueue":
        """Startup NATS connection."""
        import nats

        self.logger.info("connecting_to_nats", url=self.settings.url)
        self.nats = nats.NATS()
        started = False
        try:
            try:
                await asyncio.wait_for(
                    self.nats.connect(
                        self.settings.url,
                        user=self.settings.user,
                        password=self.settings.password,
                    ),
                    timeout=NATS_CONNECT_TIMEOUT,
                )
            except TimeoutError as e:
                raise TimeoutError(
                    f"NATS connection timed out after {NATS_CONNECT_TIMEOUT} seconds"
                ) from e
            self.js = self.nats.jetstream()
            self.logger.info("nats_connected", url=self.settings.url)
            self.audio_store = await self._init_store(
                bucket=self.settings.audio_bucket, ttl=self.settings.ttl
            )
            self.logger.info("init", bucket=self.settings.audio_bucket)
            self.results_store = await self._init_store(
                bucket=self.settings.results_bucket, ttl=self.settings.ttl
            )
            self.logger.info("init", bucket=self.settings.results_bucket)
            self.jobs_kv = await self._init_kv(
                bucket=self.settings.jobs_bucket, ttl=self.settings.ttl
            )
            await self.ensure_stream(
                StreamConfig(
                    name=StreamName.JOBS.value,
                    subjects=QueueName.all(),
                    retention=RetentionPolicy.WORK_QUEUE,
                    storage=StorageType.FILE,
                    max_age=1 * 24 * 3600,
                )
            )
            ## register to make sure we get advisories about max redeliveries, etc
            await self.ensure_stream(
                StreamConfig(
                    name=StreamName.ADVISORIES.value,
                    subjects=["$JS.EVENT.ADVISORY.>"],
                    retention=RetentionPolicy.LIMITS,
                    storage=StorageType.FILE,
                    max_age=7 * 24 * 3600,
                )
            )
            started = True
            return self
        finally:
            if not started:
                await self.nats.close()
                self.nats = None

    async def ensure_stream(self, cfg: StreamConfig) -> None:
        try:
            await self.js.stream_info(cfg.name)
        except NotFoundError:
            await self.js.add_stream(cfg)
            self.logger.info("stream_created", subjects=cfg.subjects)
        else:
            info = await self.js.update_stream(cfg)
            self.logger.info("stream_updated", subjects=info.config.subjects)

    async def close(self) -> None:
        """Close NATS connection."""
        self.logger.info("closing_nats_connection")
        if self.nats:
            await self.nats.drain()
            await self.nats.close()
            self.logger.info("nats_connection_closed")

    async def _init_store(self, bucket: str, ttl: int) -> ObjectStore:
        try:
            return await self.js.object_store(bucket=bucket)
        except BucketNotFoundError:
            self.logger.info("creating_object_store", bucket=bucket, ttl=ttl)
            return await self.js.create_object_store(
                bucket=bucket,
                config=ObjectStoreConfig(
                    bucket=bucket,
                    ttl=ttl,
                    description=f"Bucket {bucket}",
                    storage=StorageType.FILE,
                ),
            )

    async def _init_kv(self, bucket: str, ttl: int) -> KeyValue:
        try:
            return await self.js.key_value(bucket=bucket)
        except BucketNotFoundError:
            self.logger.info("creating_kv_store", bucket=bucket, ttl=ttl)
            return await self.js.create_key_value(
                bucket=bucket,
                config=KeyValueConfig(
                    bucket=bucket,
                    ttl=ttl,
                    description=f"Bucket {bucket}",
                    storage=StorageType.FILE,
                ),
            )

    async def save_audio_file(self, file: Any, job_id: str, filename: str) -> str:
        """Validate and save uploaded file.

        Args:
            file: Uploaded file
            job_id: Job ID for organizing files
            filename: Name of the file

        Returns:
            Saved file path
        """
        key = audio_key(job_id, filename)
        info = await self.audio_store.put(
            key,
            file,
            meta=ObjectMeta(name=job_id, description=filename),
        )
        self.logger.info(
            "file_saved_to_nats",
            job_id=job_id,
            filename=filename,
            size=info.size,
            bucket=self.settings.audio_bucket,
        )
        return job_id

    async def save_result_file(self, txt: str, job_id: str, result: Results) -> str:
        """Validate and save uploaded file.

        Args:
            txt: Result text to save
            job_id: Job ID for organizing files
            result: Result type (e.g., TRANSCRIPTION_JSON, DIARIZATION_RTTM)
        Returns:
            Saved file path
        """
        name = result_key(job_id, result)
        info = await self.results_store.put(
            name,
            data=txt.encode(),
            meta=ObjectMeta(name=job_id, description=result.value),
        )
        self.logger.info(
            "file_saved_to_nats",
            job_id=name,
            filename=result.value,
            size=info.size,
            bucket=self.settings.results_bucket,
        )
        return job_id

    async def start_job(self, job_id: str, file_name: str, params: dict) -> str:
        """Enqueue a transcribe job by pushing job_id to queue.

        Args:
            job_id: Job ID
            file_name: Name of the audio file
            params: Job parameters (recognizer, numberOfSpeakers, etc)

        Returns:
            Job ID

        Raises:
            RedisConnectionError: If Redis connection fails
        """
        try:
            # Create job object
            job_data = TranscriptionJob(
                id=job_id,
                status=JobStatus.UPLOADED,
                file=file_name,
                params=params,
                started_at=datetime.now(UTC),
                status_at=datetime.now(UTC),
                progress=10,
                error_code=None,
                text=None,
                error="",
                available_results=None,
            )

            await self.jobs_kv.put(job_key(job_id), job_data.model_dump_json().encode())

            await self.js.publish(
                QueueName.START.value,
                job_id.encode(),
                headers={"Id": job_id},
            )
            return job_id
        except Exception as e:
            self.logger.error(
                "failed_to_enqueue_transcribe", job_id=job_id, error=str(e)
            )
            raise

    async def pull_subscribe(
        self, stream: StreamName, queue: QueueName, durable: str, max_deliver: int = 3
    ):
        return await self.js.pull_subscribe(
            queue.value,  # subject
            durable=durable,
            stream=stream.value,
            config=ConsumerConfig(ack_wait=ACK_WAIT, max_deliver=max_deliver),
        )

    async def get_job(self, job_id: str) -> TranscriptionJob | None:
        """Get job by ID from Redis.

        Args:
            job_id: Job ID

        Returns:
            TranscriptionJob or None if not found
        """
        try:
            entry = await self.jobs_kv.get(job_key(job_id))
            if not entry or not entry.value:
                return None
            job_json = entry.value.decode()
        except KeyNotFoundError:
            return None
        return TranscriptionJob.model_validate_json(job_json)

    async def get_file(self, job_id, result: Results) -> bytes | None:
        try:
            res = await self.results_store.get(result_key(job_id, result))
        except ObjectNotFoundError:
            return None  # missing or expired by TTL
        except Exception as e:
            self.logger.error(
                "failed_to_get_bytes", job_id=job_id, name=result.value, error=str(e)
            )
            raise
        return res.data

    async def get_txt(self, job_id, result: Results) -> str | None:
        res = await self.get_file(job_id, result)
        if res is not None:
            return res.decode()
        return None

    async def connected(self) -> bool:
        if self.nats:
            return self.nats.is_connected
        return False

    async def watch_job(self, job_id: str):
        # default include_history=False: first the latest value, then live updates
        return await self.jobs_kv.watch(job_key(job_id), ignore_deletes=False)

    async def _delete_quiet(self, store: ObjectStore, name: str) -> None:
        try:
            await store.delete(name)
            self.logger.info("deleted_object_from_nats", name=name)
        except ObjectNotFoundError:
            pass  # already gone

    async def _delete_kv_quiet(self, kv, key: str) -> None:
        try:
            await kv.purge(key)
            self.logger.info("deleted_kv_from_nats", key=key)
        except NoKeysError:  # bucket is empty
            pass

    async def delete(self, job_id: str) -> None:
        try:
            job = await self.get_job(job_id)
            if not job:
                raise JobNotFoundError(job_id)

            # audio
            for f in [job.file, AUDIO_16k_NAME]:
                await self._delete_quiet(self.audio_store, audio_key(job_id, f))

            # results
            for f in Results:
                await self._delete_quiet(self.results_store, result_key(job_id, f))

            # kv
            for f in KVKeys:
                await self._delete_kv_quiet(self.jobs_kv, f"{job_id}/{f.value}")

            self.logger.info("deleted_job_from_nats", job_id=job_id)
        except Exception as e:
            self.logger.error(
                "failed_to_delete_job_from_nats", job_id=job_id, error=str(e)
            )
            raise

    async def update_job(self, job: TranscriptionJob):
        """Update job in NATS KV.

        Args:
            job: TranscriptionJob to update
        """
        try:
            await self.jobs_kv.put(job_key(job.id), job.model_dump_json().encode())
            self.logger.info("updated_job_in_nats", job_id=job.id)
        except Exception as e:
            self.logger.error(
                "failed_to_update_job_in_nats", job_id=job.id, error=str(e)
            )
            raise e

    async def set_job_error(
        self,
        job_id: str,
        err_code: ErrorCode = ErrorCode.SERVICE_ERROR,
        error_str: str | Exception | None = None,
    ):
        """Set the job error code without changing its processing status.

        Args:
            job_id: Job ID
            error_str: Error message or exception
            err_code: Error code to set (default: SERVICE_ERROR)
        """
        try:
            job = await self.get_job(job_id)
            if not job:
                raise JobNotFoundError(job_id)
            job.error = str(error_str)
            job.error_code = err_code
            job.status_at = datetime.now(UTC)
            await self.update_job(job)
            self.logger.info(
                "set_job_error_in_nats", job_id=job_id, error=str(error_str)
            )
        except Exception as e:
            self.logger.error(
                "failed_to_set_job_error_in_nats", job_id=job_id, error=str(e)
            )
            raise e

    async def set_job_status(
        self, job_id: str, status: JobStatus, progress: int | None = None
    ):
        try:
            job = await self.get_job(job_id)
            if not job:
                raise JobNotFoundError(job_id)
            job.error = ""
            job.error_code = None
            job.status_at = datetime.now(UTC)
            job.status = status
            if progress is not None:
                job.progress = progress
            await self.update_job(job)
            self.logger.info(
                "set_job_status_in_nats",
                job_id=job_id,
                status=status,
                progress=progress,
            )
        except Exception as e:
            self.logger.error(
                "failed_to_set_job_status_in_nats", job_id=job_id, error=str(e)
            )
            raise e

    @asynccontextmanager
    async def temp_audio(self, job_id: str, filename: str):
        with tempfile.TemporaryDirectory(prefix=f"job-{job_id}-") as tmp_dir:
            path = Path(tmp_dir) / filename
            with path.open("wb") as f:
                await self.audio_store.get(audio_key(job_id, filename), writeinto=f)
            yield path

    async def publish(self, queue: QueueName, id_: str, payload: dict | None = None):
        """Publish a message to a NATS queue.

        Args:
            queue: Queue name
            id_: Job ID
            payload: Parameters to send
        """
        # payload = payload or {}
        # str_json = json.dumps(payload)
        await self.js.publish(
            queue.value,
            payload=id_.encode(),
            headers=None,
        )

    async def result_exists(self, job_id: str, result: Results):
        try:
            info = await self.results_store.get_info(result_key(job_id, result))
            return not info.deleted
        except ObjectNotFoundError:
            return False

    async def set_tmp_error(self, job_id, param):
        key = f"{job_id}/tmp_error"
        await self.jobs_kv.put(key, str(param).encode())

    async def get_tmp_error(self, job_id):
        key = f"{job_id}/tmp_error"
        try:
            value = await self.jobs_kv.get(key)
        except KeyNotFoundError:
            return None
        return value.value.decode() if value else None

    async def set_exhausted_job_error(self, job_id: str, error: str) -> bool:
        """Record an exhausted delivery unless the job is already terminal."""
        while True:
            try:
                entry = await self.jobs_kv.get(job_key(job_id))
            except KeyNotFoundError:
                self.logger.warning("exhausted_job_not_found", job_id=job_id)
                return False
            job = TranscriptionJob.model_validate_json(entry.value)
            if job.status == JobStatus.COMPLETED or job.error_code is not None:
                return False
            job.error = error
            job.error_code = ErrorCode.SERVICE_ERROR
            job.status_at = datetime.now(UTC)
            try:
                await self.jobs_kv.update(
                    job_key(job_id),
                    job.model_dump_json().encode(),
                    last=entry.revision,
                )
                self.logger.error("job_delivery_exhausted", job_id=job_id, error=error)
                return True
            except KeyWrongLastSequenceError:
                continue


def result_key(job_id: str, result: Results) -> str:
    return f"{job_id}/{result.value}"


def audio_key(job_id: str, name: str) -> str:
    return f"{job_id}/{name}"
