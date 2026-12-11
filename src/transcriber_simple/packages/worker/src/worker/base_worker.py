"""Base worker class for handling job queue processing."""

import time
from typing import Optional, Callable

import redis

from common.logging_config import get_logger, LoggerMixin
from worker.config import Settings

logger = get_logger(__name__)


class BaseWorker(LoggerMixin):
    """Base worker class for processing jobs from Redis queue.

    This class handles:
    - Redis connection management
    - Queue listening (blocking pop from Redis list)
    - Worker lifecycle (start/stop)
    - Graceful shutdown
    - Job processing loop
    """

    def __init__(
        self,
        settings: Settings,
        name: str,
        queue_name: str,
        job_function: Callable[[str], dict],
    ):
        """Initialize base worker.

        Args:
            settings: Settings object containing configuration
            name: Worker name for identification
            queue_name: Name of the queue to listen to (transcribe or delete)
            job_function: Callable that processes a job_id and returns result dict
        """
        self.settings = settings
        self.name = name
        self.queue_name = queue_name
        self.job_function = job_function
        self.running = False
        self.redis_conn: Optional[redis.Redis] = None

    def start(self) -> None:
        """Start the worker.

        This method blocks until the worker is stopped.
        """
        self.running = True
        consecutive_errors = 0
        max_consecutive_errors = 5
        
        while self.running:
            try:
                self.logger.info(
                    "worker_starting",
                    worker_type=self.__class__.__name__,
                    name=self.name,
                    queue=self.queue_name,
                )

                # Connect to Redis
                self.redis_conn = redis.Redis(
                    host=self.settings.redis.host,
                    port=self.settings.redis.port,
                    db=self.settings.redis.db,
                    password=self.settings.redis.password,
                    socket_timeout=self.settings.redis.socket_timeout,
                    socket_connect_timeout=self.settings.redis.socket_connect_timeout,
                    socket_keepalive=self.settings.redis.socket_keepalive,
                    decode_responses=True,
                )

                # Test connection
                self.redis_conn.ping()
                self.logger.info("redis_connection_established", worker=self.name)

                self.logger.info(
                    "worker_started",
                    worker_type=self.__class__.__name__,
                    name=self.name,
                    queue=self.queue_name,
                )

                # Main job processing loop
                self._process_jobs()
                
                # If loop exits normally, reset error counter
                consecutive_errors = 0

            except redis.ConnectionError as e:
                self.logger.error(
                    "redis_connection_error",
                    worker=self.name,
                    error=str(e),
                )
                consecutive_errors += 1
                if consecutive_errors >= max_consecutive_errors:
                    self.logger.error(
                        "max_consecutive_errors_reached",
                        worker=self.name,
                        error_count=consecutive_errors,
                    )
                    self.running = False
                    raise
                # Wait before retrying
                time.sleep(5)

            except Exception as e:
                self.logger.error(
                    "worker_error",
                    worker=self.name,
                    error=str(e),
                    exc_info=True,
                )
                consecutive_errors += 1
                if consecutive_errors >= max_consecutive_errors:
                    self.logger.error(
                        "max_consecutive_errors_reached",
                        worker=self.name,
                        error_count=consecutive_errors,
                    )
                    self.running = False
                    raise
                # Wait before retrying
                time.sleep(5)

            finally:
                # Clean up for this iteration
                if self.redis_conn:
                    try:
                        self.redis_conn.close()
                    except Exception as e:
                        self.logger.debug("error_closing_redis", error=str(e))
                self.redis_conn = None

        self.logger.info(
            "worker_stopped",
            worker_type=self.__class__.__name__,
            name=self.name,
        )

    def _process_jobs(self) -> None:
        """Main job processing loop.
        
        Blocks on Redis BLPOP waiting for job_ids, then processes them.
        Implements retry logic: if job fails, re-queue it.
        """
        redis_key = f"queue:{self.queue_name}"
        max_retries = 3  # Job retry limit
        
        while self.running:
            try:
                self._on_poll()
                # Block and wait for a job_id from the queue
                # BLPOP returns (key, value) tuple or None after timeout
                result = self.redis_conn.blpop(redis_key, timeout=1)
                
                if result:
                    # result is (key, job_id)
                    job_id = result[1]
                    self.logger.info(
                        "job_dequeued",
                        worker=self.name,
                        job_id=job_id,
                        queue=self.queue_name,
                    )
                    
                    try:
                        # Call the worker-specific job processing function
                        result_dict = self.job_function(job_id)
                        self.logger.info(
                            "job_processed",
                            worker=self.name,
                            job_id=job_id,
                            result=result_dict,
                        )
                    except Exception as e:
                        self.logger.error(
                            "job_processing_failed",
                            worker=self.name,
                            job_id=job_id,
                            error=str(e),
                            exc_info=True,
                        )
                        # Try to retrieve job and check retry count
                        try:
                            from common.job_queue import JobManager
                            job_manager = JobManager(self.settings.redis, self.settings.job)
                            job = job_manager.get_job(job_id)
                            
                            if job and job.retry_count < max_retries:
                                # Increment retry count and re-queue
                                job.retry_count += 1
                                job_manager.update_job(job)
                                self.redis_conn.rpush(redis_key, job_id)
                                self.logger.info(
                                    "job_requeued",
                                    worker=self.name,
                                    job_id=job_id,
                                    retry_count=job.retry_count,
                                )
                            else:
                                self.logger.error(
                                    "job_max_retries_exceeded",
                                    worker=self.name,
                                    job_id=job_id,
                                    retry_count=job.retry_count if job else "unknown",
                                )
                        except Exception as retry_error:
                            self.logger.error(
                                "failed_to_handle_job_retry",
                                worker=self.name,
                                job_id=job_id,
                                error=str(retry_error),
                            )
                        
            except redis.ConnectionError as e:
                self.logger.error(
                    "connection_error_in_job_loop",
                    worker=self.name,
                    error=str(e),
                )
                # Re-raise to trigger worker restart
                raise
            except Exception as e:
                self.logger.error(
                    "unexpected_error_in_job_loop",
                    worker=self.name,
                    error=str(e),
                    exc_info=True,
                )
                # Continue processing

    def _on_poll(self) -> None:
        """Perform worker-specific periodic tasks before polling."""

    def stop(self) -> None:
        """Stop the worker gracefully."""
        self.logger.info("stopping_worker", name=self.name)
        self.running = False

        if self.redis_conn:
            try:
                self.redis_conn.close()
            except Exception as e:
                self.logger.error(
                    "error_closing_redis",
                    worker=self.name,
                    error=str(e),
                )
