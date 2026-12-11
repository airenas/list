"""Cleaner worker that processes delete jobs from queue."""

import time

from worker.base_worker import BaseWorker
from worker.config import Settings
from common.job_queue import JobManager
from common.file_handler import FileHandler
from common.exceptions import JobNotFoundError
from common.logging_config import get_logger


logger = get_logger(__name__)


class CleanerWorker(BaseWorker):
    """Worker that processes delete jobs from Redis queue."""

    def __init__(self, settings: Settings, name: str = "cleaner-wrk", queue_name: str = "delete"):
        """Initialize cleaner worker.

        Args:
            settings: Settings object containing configuration
            name: Worker name for identification
            queue_name: Name of the queue to listen to
        """
        # Initialize components once in constructor
        self.job_manager = JobManager(settings.redis, settings.job)
        self.file_handler = FileHandler(settings.upload_dir, settings.job)
        self.next_cleanup_at = 0.0

        # Pass the process method and settings to base worker
        super().__init__(settings, name, queue_name, self._process_job)

    def _on_poll(self) -> None:
        now = time.monotonic()
        if now < self.next_cleanup_at:
            return
        self.next_cleanup_at = now + 3600
        self.file_handler.cleanup_old_jobs(days=3)
        removed = self.job_manager.remove_expired_queue_entries()
        logger.info("expired_queue_entries_removed", count=removed)

    def _process_job(self, job_id: str) -> dict:
        """Process a delete job from the queue.

        This method is called by RQ workers. It:
        1. Gets the job details from Redis
        2. Deletes associated files from disk
        3. Updates job status to DELETED
        4. Publishes update
        5. Removes job from Redis
        6. Logs the deletion

        Args:
            job_id: Job ID to delete

        Returns:
            Dictionary with deletion result information

        Raises:
            Exception: If deletion fails (will be caught by RQ)
        """
        logger.info("processing_delete_job", job_id=job_id)

        try:
            # Get job details before deletion
            job = self.job_manager.get_job(job_id)
            if not job:
                raise JobNotFoundError(job_id)

            # Delete files from disk
            logger.info("deleting_job_files", job_id=job_id)
            files_deleted = self.file_handler.delete_job_files(job_id)
            logger.info("job_files_deleted", job_id=job_id, success=files_deleted)

            # Delete job from Redis
            logger.info("deleting_job_from_redis", job_id=job_id)
            self.job_manager.delete_job(job_id)
            logger.info("job_deleted_from_redis", job_id=job_id)

            return {
                "job_id": job_id,
                "status": "deleted",
                "files_deleted": files_deleted,
            }

        except JobNotFoundError as e:
            logger.error("job_not_found", job_id=job_id, error=str(e))
            raise

        except Exception as e:
            logger.error(
                "unexpected_error_during_deletion",
                job_id=job_id,
                error=str(e),
                exc_info=True,
            )
            raise
