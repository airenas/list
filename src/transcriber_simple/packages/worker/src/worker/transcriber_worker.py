"""Transcriber worker that processes transcription jobs from queue."""
from zipformer_lt.asr import Transcription

from worker.base_worker import BaseWorker
from worker.config import Settings
from common.job_queue import JobManager
from common.file_handler import FileHandler
from common.models import JobStatus, Results, ErrorCode
from common.exceptions import JobProcessingError
from common.logging_config import get_logger
from worker.transcriber import ZipformerSSLTranscriber

logger = get_logger(__name__)


class TranscriberWorker(BaseWorker):
    """Worker that processes transcription jobs from Redis queue."""

    def __init__(self, settings: Settings, name: str = "transcribe-wrk", queue_name: str = "transcribe"):
        """Initialize transcriber worker.

        Args:
            settings: Settings object containing configuration
            queue_name: Name of the queue to listen to
        """
        # Initialize components once in constructor
        self.job_manager = JobManager(settings.redis, settings.job)
        self.file_handler = FileHandler(settings.upload_dir, settings.job)
        self.transcriber = ZipformerSSLTranscriber(settings.worker.model_path)

        # Pass the process method and settings to base worker
        super().__init__(settings, name, queue_name, self._process_job)

    def _process_job(self, job_id: str) -> dict:
        """Process a transcription job from the queue.

        This method is called by RQ workers. It:
        1. Gets the job details from Redis
        2. Loads the audio file
        3. Runs transcription
        4. Saves results
        5. Updates job status

        Args:
            job_id: Job ID to process

        Returns:
            Dictionary with result information

        Raises:
            Exception: If processing fails (will be caught by RQ)
        """
        logger.info("processing_transcription_job", job_id=job_id)

        try:
            # Get job details
            job = self.job_manager.get_job(job_id)
            if not job:
                raise JobProcessingError(job_id, "Job not found in Redis")

            # Update status to WORKING
            job.status = JobStatus.TR_TRANSCRIPTION
            job.progress = 20
            self.job_manager.update_job(job)
            self.job_manager.publish_job_update(job_id, job)
            logger.info("job_status_updated", job_id=job_id, status="WORKING")

            # Get audio file path
            file_path = job.file_path
            logger.info("loading_audio_file", job_id=job_id, file_path=file_path)

            # Perform transcription
            logger.info("starting_transcription", job_id=job_id)
            result: Transcription = self.transcriber.transcribe(file_path)
            logger.info("transcription_completed", job_id=job_id)

            # Update progress and result
            job.status = JobStatus.COMPLETED
            job.available_results = [Results.RESULT_FINAL_TXT]
            job.result = result.get("text")
            job.progress = 100
            job.error = None
            job.error_code = None
            self.job_manager.update_job(job)
            self.job_manager.publish_job_update(job_id, job)

            logger.info(
                "job_completed",
                job_id=job_id,
                result_length=len(result) if result else 0,
            )

            return {
                "job_id": job_id,
                "status": "completed",
                "result": result,
            }

        except JobProcessingError as e:
            logger.error("job_processing_error", job_id=job_id, error=str(e))
            try:
                job = self.job_manager.get_job(job_id)
                if job:
                    job.status = JobStatus.SERVICE_ERROR
                    job.error = str(e)
                    job.error_code = ErrorCode.SERVICE_ERROR
                    self.job_manager.update_job(job)
                    self.job_manager.publish_job_update(job_id, job)
            except Exception as update_error:
                logger.error(
                    "failed_to_update_job_status",
                    job_id=job_id,
                    error=str(update_error),
                )
            raise

        except Exception as e:
            logger.error(
                "unexpected_error_during_transcription",
                job_id=job_id,
                error=str(e),
                exc_info=True,
            )
            try:
                job = self.job_manager.get_job(job_id)
                if job:
                    job.status = JobStatus.SERVICE_ERROR
                    job.error = str(e)
                    job.error_code = ErrorCode.SERVICE_ERROR
                    self.job_manager.update_job(job)
                    self.job_manager.publish_job_update(job_id, job)
            except Exception as update_error:
                logger.error(
                    "failed_to_update_job_status",
                    job_id=job_id,
                    error=str(update_error),
                )
            raise JobProcessingError(job_id, str(e))
