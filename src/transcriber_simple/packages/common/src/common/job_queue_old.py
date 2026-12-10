"""Redis job queue management with connection pooling and error handling."""
import json
import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Optional, Callable, Any

import redis
from redis.connection import ConnectionPool
from rq import Queue, Retry
from rq.job import Job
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
    """Manages transcription jobs in Redis with two separate queues."""

    def __init__(self, redis_settings: RedisSettings, job_settings: JobSettings):
        """Initialize job manager with connection pool and two queues."""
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
            
            # Two separate queues
            self.queue_transcribe = Queue('transcribe', connection=self.redis_conn)
            self.queue_delete = Queue('delete', connection=self.redis_conn)
            
            self.logger.info("Redis connection established successfully")
        except Exception as e:
            self.logger.error("failed_to_connect_redis", error=str(e))
            raise RedisConnectionError(str(e))

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        retry=retry_if_exception_type(redis.ConnectionError),
    )
    def enqueue_transcribe(self, job_id: Optional[str], file_path: str, params: dict) -> str:
        """Enqueue a transcribe job.
        
        Args:
            job_id: Job ID or None to generate one
            file_path: Path to audio file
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
            
            # Store full job in Redis
            self.redis_conn.set(
                f"job:{job_id}",
                job_data.model_dump_json(),
                ex=self.job_settings.result_ttl
            )
            
            # Enqueue just the job_id to transcribe queue with retry
            # Use string reference to function: 'package.module.function'
            rq_job = self.queue_transcribe.enqueue(
                'worker.transcriber_worker.process_transcription_job',
                job_id,
                retry=Retry(
                    max=self.job_settings.max_retries,
                    interval=[self.job_settings.retry_delay]
                ),
                job_timeout=self.job_settings.timeout,
            )
            
            self.logger.info(
                "job_enqueued_transcribe",
                job_id=job_id,
                file_path=file_path,
                rq_job_id=rq_job.id
            )
            return job_id
            
        except redis.ConnectionError as e:
            self.logger.error("redis_connection_error", job_id=job_id, error=str(e))
            raise RedisConnectionError(str(e))
        except Exception as e:
            self.logger.error("failed_to_enqueue_transcribe", job_id=job_id, error=str(e))
            raise

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        retry=retry_if_exception_type(redis.ConnectionError),
    )
    def enqueue_delete(self, job_id: str) -> str:
        """Enqueue a delete job.
        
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
            
            # Update status to DELETING
            job.status = JobStatus.DELETING
            job.status_at = datetime.now(timezone.utc)
            self.update_job(job)
            
            # Enqueue to delete queue with retry
            # Use string reference to function: 'package.module.function'
            rq_job = self.queue_delete.enqueue(
                'worker.cleaner_worker.process_delete_job',
                job_id,
                retry=Retry(max=2, interval=[30]),
                job_timeout=600,
            )
            
            self.logger.info(
                "job_enqueued_delete",
                job_id=job_id,
                rq_job_id=rq_job.id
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
        """Create a new transcription job.

        Args:
            audio_file_path: Path to audio file
            metadata: Optional metadata dictionary

        Returns:
            Job ID

        Raises:
            RedisConnectionError: If Redis connection fails
        """
        if not metadata:
            metadata = {}
        job_id = str(uuid.uuid4())
        try:
            job_data = TranscriptionJob(
                id=job_id,
                status=JobStatus.UPLOADED,
                started_at=datetime.now(timezone.utc),
                status_at=datetime.now(timezone.utc),
                file_path=audio_file_path,
                progress=10,
                error_code=None,
                error="",
                result=None,
                metadata=metadata,
            )

            serialized_job_data = JobManager._serialize_job(job_data)
            self.redis_conn.hset(f"job:{job_id}", mapping=serialized_job_data)
            self.redis_conn.expire(f"job:{job_id}", self.job_settings.result_ttl)

            self.logger.info("job_created", job_id=job_id, file_path=audio_file_path)
            return job_id
        except redis.ConnectionError as e:
            self.logger.error("redis_connection_error", job_id=job_id, error=str(e))
            raise RedisConnectionError(str(e))
        except Exception as e:
            self.logger.error("failed_to_create_job", job_id=job_id, error=str(e))
            raise

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        retry=retry_if_exception_type(redis.ConnectionError),
    )
    def get_job(self, job_id: str) -> Optional[TranscriptionJob]:
        """Get complete job from Redis.
        
        Args:
            job_id: Job ID
            
        Returns:
            TranscriptionJob or None if not found
            
        Raises:
            RedisConnectionError: If Redis connection fails
        """
        try:
            job_json = self.redis_conn.get(f"job:{job_id}")
            if not job_json:
                self.logger.warning("job_not_found", job_id=job_id)
                return None
            
            return TranscriptionJob.model_validate_json(job_json)
            
        except redis.ConnectionError as e:
            self.logger.error("redis_connection_error", job_id=job_id, error=str(e))
            raise RedisConnectionError(str(e))
        except Exception as e:
            self.logger.error("failed_to_get_job", job_id=job_id, error=str(e))
            raise

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        retry=retry_if_exception_type(redis.ConnectionError),
    )
    def update_job(self, job: TranscriptionJob) -> None:
        """Update entire job in Redis.
        
        Args:
            job: TranscriptionJob object to update
            
        Raises:
            RedisConnectionError: If Redis connection fails
        """
        try:
            self.redis_conn.set(
                f"job:{job.id}",
                job.model_dump_json(),
                ex=self.job_settings.result_ttl
            )
            self.logger.info("job_updated", job_id=job.id, status=job.status.value)
            
        except redis.ConnectionError as e:
            self.logger.error("redis_connection_error", job_id=job.id, error=str(e))
            raise RedisConnectionError(str(e))
        except Exception as e:
            self.logger.error("failed_to_update_job", job_id=job.id, error=str(e))
            raise

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        retry=retry_if_exception_type(redis.ConnectionError),
    )
    def delete_job(self, job_id: str) -> None:
        """Delete a specific job from Redis.

        Args:
            job_id: Job ID to delete

        Raises:
            JobNotFoundError: If job doesn't exist
            RedisConnectionError: If Redis connection fails
        """
        try:
            if not self.redis_conn.exists(f"job:{job_id}"):
                raise JobNotFoundError(job_id)

            self.redis_conn.delete(f"job:{job_id}")
            self.logger.info("job_deleted", job_id=job_id)
        except redis.ConnectionError as e:
            self.logger.error("redis_connection_error", job_id=job_id, error=str(e))
            raise RedisConnectionError(str(e))
        except JobNotFoundError:
            raise
        except Exception as e:
            self.logger.error("failed_to_delete_job", job_id=job_id, error=str(e))
            raise

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        retry=retry_if_exception_type(redis.ConnectionError),
    )
    def clear_queue(self, queue_name: str = 'transcribe') -> int:
        """Clear all jobs from a queue.
        
        Args:
            queue_name: 'transcribe' or 'delete'
            
        Returns:
            Number of jobs cleared
            
        Raises:
            RedisConnectionError: If Redis connection fails
        """
        try:
            queue = self.queue_transcribe if queue_name == 'transcribe' else self.queue_delete
            count = 0
            
            for job_id in queue.job_ids:
                try:
                    job = Job.fetch(job_id, connection=self.redis_conn)
                    job.delete()
                    count += 1
                except Exception as e:
                    self.logger.warning(f"failed_to_delete_rq_job", job_id=job_id, error=str(e))
            
            self.logger.info("queue_cleared", queue_name=queue_name, count=count)
            return count
            
        except redis.ConnectionError as e:
            self.logger.error("redis_connection_error", error=str(e))
            raise RedisConnectionError(str(e))
        except Exception as e:
            self.logger.error("failed_to_clear_queue", queue_name=queue_name, error=str(e))
            raise

    def close(self) -> None:
        """Close Redis connection pool."""
        try:
            self.connection_pool.disconnect()
            self.logger.info("redis_connection_closed")
        except Exception as e:
            self.logger.error("failed_to_close_redis", error=str(e))

    def publish_job_update(self, job_id: str, job: TranscriptionJob) -> None:
        """Publish job status update to Redis pub/sub channel.
        
        Args:
            job_id: Job ID
            job: Updated TranscriptionJob object
        """
        try:
            channel = f"job:{job_id}:updates"
            message = job.model_dump_json()
            self.redis_conn.publish(channel, message)
            self.logger.debug("job_update_published", job_id=job_id, channel=channel)
        except Exception as e:
            self.logger.error("failed_to_publish_job_update", job_id=job_id, error=str(e))

    def subscribe_job_updates(self, job_id: str):
        """Subscribe to job status updates via Redis pub/sub.
        
        Args:
            job_id: Job ID to monitor
            
        Returns:
            PubSub object subscribed to job channel
        """
        try:
            channel = f"job:{job_id}:updates"
            pubsub = self.redis_conn.pubsub()
            pubsub.subscribe(channel)
            self.logger.debug("subscribed_to_job_updates", job_id=job_id, channel=channel)
            return pubsub
        except Exception as e:
            self.logger.error("failed_to_subscribe_job_updates", job_id=job_id, error=str(e))
            raise
