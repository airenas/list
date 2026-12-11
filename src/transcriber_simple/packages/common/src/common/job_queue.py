"""Redis-based job queue with producer-consumer decoupling.

Producer (Gateway): Pushes job_id to queue channels
Consumer (Workers): Listens on queue channels, processes jobs by job_id
Job data: Stored separately in Redis, keyed by job_id
"""

import uuid
from datetime import datetime, timezone
from typing import Optional

import redis
from redis.connection import ConnectionPool
from tenacity import (
    retry,
    stop_after_attempt,
    wait_exponential,
    retry_if_exception_type,
)

from common.config import RedisSettings, JobSettings
from common.exceptions import RedisConnectionError, JobNotFoundError
from common.logging_config import LoggerMixin
from common.models import JobStatus, TranscriptionJob


class JobManager(LoggerMixin):
    """Manages transcription jobs using Redis lists as message queues.

    Design:
    - Gateway pushes job_id to channel (queue list)
    - Workers pop job_id from channel
    - Job data stored in Redis hash by job_id
    - No coupling between producer and consumer
    """

    def __init__(self, redis_settings: RedisSettings, job_settings: JobSettings):
        """Initialize job manager with connection pool."""
        self.settings = redis_settings
        self.job_settings = job_settings
        try:
            self.connection_pool = ConnectionPool(
                host=self.settings.host,
                port=self.settings.port,
                db=self.settings.db,
                password=self.settings.password,
                socket_timeout=self.settings.socket_timeout,
                socket_connect_timeout=self.settings.socket_connect_timeout,
                socket_keepalive=self.settings.socket_keepalive,
                socket_keepalive_options=self.settings.socket_keepalive_options,
                max_connections=self.settings.max_connections,
                decode_responses=True,
            )
            self.redis_conn = redis.Redis(connection_pool=self.connection_pool)
            self.redis_conn.ping()

            self.logger.info("Redis connection established successfully")
        except Exception as e:
            self.logger.error("failed_to_connect_redis", error=str(e))
            raise RedisConnectionError(str(e))

    def close(self) -> None:
        """Close the Redis client and its connection pool."""
        try:
            self.redis_conn.close()
        finally:
            self.connection_pool.disconnect()

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        retry=retry_if_exception_type(redis.ConnectionError),
    )
    def enqueue_transcribe(
        self, job_id: Optional[str], file_path: str, params: dict
    ) -> str:
        """Enqueue a transcribe job by pushing job_id to queue.

        Args:
            job_id: Job ID or None to generate one
            file_path: Path to audio file (on disk)
            params: Job parameters (recognizer, numberOfSpeakers, etc)

        Returns:
            Job ID

        Raises:
            RedisConnectionError: If Redis connection fails
        """
        try:
            # Generate job_id if not provided
            if not job_id:
                job_id = str(uuid.uuid4())

            # Create job object
            job_data = TranscriptionJob(
                id=job_id,
                status=JobStatus.UPLOADED,
                file_path=file_path,
                params=params,
                started_at=datetime.now(timezone.utc),
                status_at=datetime.now(timezone.utc),
                progress=10,
                error_code=None,
                error="",
                result=None,
                retry_count=0,
            )

            # Store full job in Redis (expires after TTL)
            self.redis_conn.set(
                f"job:{job_id}",
                job_data.model_dump_json(),
                ex=self.job_settings.result_ttl,
            )

            # Push job_id to transcribe queue (FIFO list)
            # Workers will pop from this queue and process by job_id
            self.redis_conn.rpush("queue:transcribe", job_id)

            self.logger.info(
                "job_enqueued_transcribe",
                job_id=job_id,
                file_path=file_path,
            )
            return job_id

        except redis.ConnectionError as e:
            self.logger.error("redis_connection_error", job_id=job_id, error=str(e))
            raise RedisConnectionError(str(e))
        except Exception as e:
            self.logger.error(
                "failed_to_enqueue_transcribe", job_id=job_id, error=str(e)
            )
            raise

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        retry=retry_if_exception_type(redis.ConnectionError),
    )
    def enqueue_delete(self, job_id: str) -> str:
        """Enqueue a delete job by pushing job_id to delete queue.

        Args:
            job_id: Job ID to delete

        Returns:
            Job ID

        Raises:
            JobNotFoundError: If job doesn't exist
            RedisConnectionError: If Redis connection fails
        """
        try:
            job = self.get_job(job_id)
            if not job:
                raise JobNotFoundError(job_id)

            # Push job_id to delete queue (FIFO list)
            self.redis_conn.rpush("queue:delete", job_id)

            self.logger.info(
                "job_enqueued_delete",
                job_id=job_id,
            )
            return job_id

        except redis.ConnectionError as e:
            self.logger.error("redis_connection_error", job_id=job_id, error=str(e))
            raise RedisConnectionError(str(e))
        except JobNotFoundError:
            raise
        except Exception as e:
            self.logger.error("failed_to_enqueue_delete", job_id=job_id, error=str(e))
            raise

    def dequeue_transcribe(self, timeout: int = 1) -> Optional[str]:
        """Dequeue a job_id from transcribe queue (blocking).

        Args:
            timeout: Blocking timeout in seconds (0 = no block, > 0 = block)

        Returns:
            Job ID or None if queue is empty
        """
        try:
            # BLPOP blocks until item available or timeout
            result = self.redis_conn.blpop("queue:transcribe", timeout=timeout)
            if result:
                # result is (key, value) tuple
                return result[1]
            return None
        except redis.ConnectionError as e:
            self.logger.error("redis_connection_error", error=str(e))
            raise RedisConnectionError(str(e))
        except Exception as e:
            self.logger.error("failed_to_dequeue_transcribe", error=str(e))
            return None

    def dequeue_delete(self, timeout: int = 1) -> Optional[str]:
        """Dequeue a job_id from delete queue (blocking).

        Args:
            timeout: Blocking timeout in seconds (0 = no block, > 0 = block)

        Returns:
            Job ID or None if queue is empty
        """
        try:
            # BLPOP blocks until item available or timeout
            result = self.redis_conn.blpop("queue:delete", timeout=timeout)
            if result:
                # result is (key, value) tuple
                return result[1]
            return None
        except redis.ConnectionError as e:
            self.logger.error("redis_connection_error", error=str(e))
            raise RedisConnectionError(str(e))
        except Exception as e:
            self.logger.error("failed_to_dequeue_delete", error=str(e))
            return None

    def get_job(self, job_id: str) -> Optional[TranscriptionJob]:
        """Get job by ID from Redis.

        Args:
            job_id: Job ID

        Returns:
            TranscriptionJob or None if not found
        """
        try:
            job_json = self.redis_conn.get(f"job:{job_id}")
            if not job_json:
                return None
            return TranscriptionJob.model_validate_json(job_json)
        except Exception as e:
            self.logger.error("failed_to_get_job", job_id=job_id, error=str(e))
            return None

    def update_job(self, job: TranscriptionJob) -> None:
        """Update job in Redis.

        Args:
            job: TranscriptionJob to update
        """
        try:
            updated = self.redis_conn.set(
                f"job:{job.id}",
                job.model_dump_json(),
                xx=True,
                keepttl=True,
            )
            if not updated:
                self.logger.warning("job_update_skipped_missing", job_id=job.id)
        except Exception as e:
            self.logger.error("failed_to_update_job", job_id=job.id, error=str(e))

    def remove_expired_queue_entries(self) -> int:
        """Remove queued job IDs whose Redis records have expired."""
        removed = 0
        for queue in ("queue:transcribe", "queue:delete"):
            for job_id in self.redis_conn.lrange(queue, 0, -1):
                if not self.redis_conn.exists(f"job:{job_id}"):
                    removed += self.redis_conn.lrem(queue, 0, job_id)
                    self.logger.info(
                        "removed_expired_queue_entry", queue=queue, job_id=job_id
                    )
        return removed

    def delete_job(self, job_id: str) -> bool:
        """Delete the job record and any queue entries for it.

        Args:
            job_id: Job ID to delete

        Returns:
            True if the job record existed and was deleted, False otherwise
        """
        try:
            key = f"job:{job_id}"
            pipe = self.redis_conn.pipeline()
            pipe.delete(key, f"{key}:updates")
            pipe.lrem("queue:transcribe", 0, job_id)
            pipe.lrem("queue:delete", 0, job_id)
            deleted, transcribe_removed, delete_removed = pipe.execute()
            self.logger.info(
                "job_deleted",
                job_id=job_id,
                keys_deleted=deleted,
                transcribe_queue_entries_removed=transcribe_removed,
                delete_queue_entries_removed=delete_removed,
            )
            return deleted > 0
        except Exception as e:
            self.logger.error("failed_to_delete_job", job_id=job_id, error=str(e))
            return False

    def publish_job_update(self, job_id: str, job: TranscriptionJob) -> None:
        """Publish job status update via Redis pub/sub.

        Args:
            job_id: Job ID
            job: Updated job object
        """
        try:
            # Publish to job-specific channel for WebSocket subscribers
            self.redis_conn.publish(f"job:{job_id}:updates", job.model_dump_json())
            self.logger.debug(
                "job_update_published", job_id=job_id, status=job.status.value
            )
        except Exception as e:
            self.logger.error(
                "failed_to_publish_job_update", job_id=job_id, error=str(e)
            )

    def subscribe_job_updates(self, job_id: str):
        """Subscribe to job status updates via Redis pub/sub.

        Args:
            job_id: Job ID to subscribe to

        Returns:
            PubSub object for listening to updates
        """
        try:
            pubsub = self.redis_conn.pubsub()
            pubsub.subscribe(f"job:{job_id}:updates")
            self.logger.debug("subscribed_to_job_updates", job_id=job_id)
            return pubsub
        except Exception as e:
            self.logger.error(
                "failed_to_subscribe_job_updates", job_id=job_id, error=str(e)
            )
            raise
