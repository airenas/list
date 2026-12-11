"""REST API endpoints for transcriber service."""

import asyncio
import json
import uuid
from typing import Optional
from urllib.parse import quote

from fastapi import (
    FastAPI,
    UploadFile,
    File,
    Form,
    HTTPException,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import JSONResponse, FileResponse
from starlette.responses import Response

from common.exceptions import (
    TranscriberException,
    JobNotFoundError,
    FileTooLargeError,
    UnsupportedFormatError,
    RedisConnectionError,
)
from common.file_handler import FileHandler
from common.job_queue import JobManager
from common.logging_config import get_logger, LoggerMixin
from common.models import (
    JobStatus,
    TranscriptionJob,
    Results,
)
from gateway.config import Settings
from gateway.models import StatusResponse, UploadResponse, CleanResponse

logger = get_logger(__name__)


def to_status_response(job: TranscriptionJob) -> StatusResponse:
    if not job:
        return StatusResponse(
            id="",
            status=JobStatus.NOT_FOUND.value,
            error="Job not found",
            errorCode=JobStatus.NOT_FOUND.value,
            audioReady=False,
            avResults=None,
            recognizedText=None,
            progress=0,
            text="",
            completed=False,
        )
    return StatusResponse(
        id=job.id,
        status=job.status.value,
        error=job.error,
        errorCode=job.error_code.value if job.error_code else "",
        audioReady=False,
        avResults=job.available_results,
        recognizedText=job.result,
        text=job.result,
        progress=job.progress,
        completed=job.status == JobStatus.COMPLETED and job.error_code is None,
    )


class APIServer(LoggerMixin):
    """REST API server for transcriber service."""

    def __init__(self, settings: Settings):
        """Initialize API server."""
        self.settings = settings
        self.path_prefix = settings.server.path_prefix
        self.app = FastAPI(
            title="Transcriber API",
            description="ASR Transcriber REST API with Redis job queue",
            version="0.1.0",
        )
        self.job_manager: JobManager | None = None
        self.file_handler = FileHandler(
            upload_dir=settings.server.upload_dir, job_settings=settings.job
        )
        self._setup_routes()
        self._setup_exception_handlers()

    def _setup_routes(self) -> None:
        """Setup API routes."""

        self.logger.info("Setting up API routes with path prefix: %s", self.path_prefix)

        @self.app.on_event("startup")
        async def startup():
            """Initialize connections on startup."""
            try:
                self.job_manager = JobManager(
                    redis_settings=self.settings.redis, job_settings=self.settings.job
                )
                self.logger.info("api_server_started")
            except Exception as e:
                self.logger.error("failed_to_start_server", error=str(e))
                raise

        @self.app.on_event("shutdown")
        async def shutdown():
            """Cleanup on shutdown."""
            if self.job_manager:
                self.job_manager.close()
            self.logger.info("api_server_shutdown")

        @self.app.post(
            f"{self.path_prefix}/transcriber/upload",
            status_code=202,
            response_model=UploadResponse,
            tags=["transcriber"],
            summary="Upload audio file for transcription",
        )
        async def upload(
            recognizer: Optional[str] = Form(None),
            numberOfSpeakers: Optional[int] = Form(None),
            file: UploadFile = File(...),
        ):
            """Upload audio file and queue for transcription.

            Args:
                recognizer: Recognizer/ASR model name (e.g., 'ben')
                numberOfSpeakers: Number of speakers in audio
                file: Audio file to transcribe

            Returns:
                Job ID as string in JSON
            """
            if not self.job_manager:
                raise HTTPException(
                    status_code=503,
                    detail="Service unavailable: Job manager not initialized",
                )

            try:
                # Generate job ID first
                job_id = str(uuid.uuid4())

                # Stream file directly to upload directory (no memory overhead)
                # FileHandler will check size and format while streaming
                saved_path = await self.file_handler.save_file_stream(
                    file=file,
                    job_id=job_id,
                    filename=file.filename or "audio",
                )

                # Create params dict for the job
                params = {}
                if recognizer:
                    params["recognizer"] = recognizer
                if numberOfSpeakers:
                    params["numberOfSpeakers"] = numberOfSpeakers

                # Enqueue transcribe job with the same job_id
                self.job_manager.enqueue_transcribe(
                    job_id=job_id,
                    file_path=str(saved_path),
                    params=params,
                )

                self.logger.info(
                    "file_uploaded",
                    job_id=job_id,
                    filename=file.filename,
                    recognizer=recognizer,
                    number_of_speakers=numberOfSpeakers,
                )

                return UploadResponse(id=job_id, message=None)

            except FileTooLargeError as e:
                raise HTTPException(status_code=413, detail=e.message)
            except UnsupportedFormatError as e:
                raise HTTPException(status_code=400, detail=e.message)
            except TranscriberException as e:
                raise HTTPException(status_code=400, detail=e.message)
            except HTTPException as e:
                self.logger.error("upload_failed", error=str(e))
                raise e
            except Exception as e:
                self.logger.error("upload_failed", error=str(e))
                raise HTTPException(status_code=500, detail="Upload failed")

        @self.app.get(
            f"{self.path_prefix}/status.service/status/{{job_id}}",
            response_model=StatusResponse,
            tags=["status"],
            summary="Get job status",
        )
        async def get_status(job_id: str) -> StatusResponse:
            """Get transcription job status.

            Args:
                job_id: Job ID

            Returns:
                StatusResponse with job status and progress
            """
            if not self.job_manager:
                raise HTTPException(
                    status_code=503,
                    detail="Service unavailable: Job manager not initialized",
                )

            try:
                job = self.job_manager.get_job(job_id)
                if not job:
                    raise JobNotFoundError(job_id)

                return to_status_response(job)
            except JobNotFoundError as e:
                raise HTTPException(status_code=404, detail=e.message)
            except HTTPException as e:
                self.logger.error("get_status_failed", job_id=job_id, error=str(e))
                raise e
            except RedisConnectionError as e:
                raise HTTPException(status_code=503, detail=e.message)
            except Exception as e:
                self.logger.error("get_status_failed", job_id=job_id, error=str(e))
                raise HTTPException(status_code=500, detail="Failed to get status")

        @self.app.websocket(f"{self.path_prefix}/status.service/subscribe")
        async def websocket_status(websocket: WebSocket):
            if not self.job_manager:
                await websocket.close(code=1011, reason="Service unavailable")
                return
            await websocket.accept()
            pubsub = None
            job_id = None
            try:
                job_id = (await asyncio.wait_for(websocket.receive_text(), 5)).strip()
                self.logger.info("websocket_status_connected", job_id=job_id)

                # subscribe FIRST, then read current state (sync calls, run in threads)
                pubsub = await asyncio.to_thread(
                    self.job_manager.subscribe_job_updates, job_id
                )
                job = await asyncio.to_thread(self.job_manager.get_job, job_id)
                if not job:
                    await websocket.send_json({"error": "Job not found", "id": job_id})
                    await websocket.close(code=1008, reason="Job not found")
                    return

                self.logger.info(
                    "websocket_status_initial", job_id=job_id, status=job.status.value
                )
                await websocket.send_json(to_status_response(job).model_dump())

                if job.status in (JobStatus.COMPLETED, JobStatus.SERVICE_ERROR):
                    self.logger.info(
                        "exit_websocket", job_id=job_id, status=job.status.value
                    )
                    await websocket.close(code=1000)
                    return

                async def pump():
                    last_msg = None
                    while True:
                        msg = await asyncio.to_thread(
                            pubsub.get_message,
                            ignore_subscribe_messages=True,
                            timeout=5.0,
                        )
                        if msg is None:
                            # fallback in case a pub/sub message was missed
                            j = await asyncio.to_thread(
                                self.job_manager.get_job, job_id
                            )
                            if j is None:
                                return
                        else:
                            j = TranscriptionJob.model_validate(json.loads(msg["data"]))

                        if last_msg == j:
                            self.logger.info(
                                "websocket_status_update skip (same)",
                                job_id=job_id,
                                status=j.status.value,
                            )
                            continue
                        last_msg = j
                        self.logger.info(
                            "websocket_status_update",
                            job_id=job_id,
                            status=j.status.value,
                        )
                        await websocket.send_json(to_status_response(j).model_dump())
                        if j.status in (JobStatus.COMPLETED, JobStatus.SERVICE_ERROR):
                            self.logger.info(
                                "exit_websocket", job_id=job_id, status=j.status.value
                            )
                            return

                async def watch_client():
                    while True:
                        text = (
                            await websocket.receive_text()
                        )  # raises WebSocketDisconnect
                        self.logger.info("websocket_status_initial", text=text)

                tasks = [
                    asyncio.create_task(pump()),
                    asyncio.create_task(watch_client()),
                ]
                done, pending = await asyncio.wait(
                    tasks, return_when=asyncio.FIRST_COMPLETED
                )
                for t in pending:
                    t.cancel()
                for t in done:
                    t.result()

                self.logger.info("exit_websocket", job_id=job_id)

                await websocket.close(code=1000, reason="Job finished")

            except WebSocketDisconnect:
                self.logger.info("websocket_status_disconnected", job_id=job_id)
            except Exception as e:
                self.logger.error(
                    "websocket_status_failed", job_id=job_id, error=str(e)
                )
                try:
                    await websocket.close(code=1011)
                except Exception:
                    pass
            finally:
                if pubsub:
                    try:

                        def unsubscribe_and_close():
                            pubsub.unsubscribe()
                            pubsub.close()
                            self.logger.info("closed pubsub", job_id=job_id)

                        await asyncio.to_thread(unsubscribe_and_close)
                    except Exception as e:
                        self.logger.error(
                            "failed_to_close_pubsub", job_id=job_id, error=str(e)
                        )

        # @self.app.websocket(f"{self.path_prefix}/status.service/subscribe")
        # async def websocket_status(websocket: WebSocket):
        #     """WebSocket endpoint for real-time job status updates using Redis pub/sub.
        #
        #     First message should contain the job_id to monitor.
        #     Subsequent messages are status updates published by workers:
        #         {"id": str, "status": str, "created_at": str, "started_at": str, "completed_at": str, "progress": int}
        #     """
        #     if not self.job_manager:
        #         await websocket.close(code=1011, reason="Service unavailable")
        #         return
        #
        #     await websocket.accept()
        #     pubsub = None
        #     job_id = None
        #
        #     try:
        #         # Receive job ID as first message
        #         job_id = (await asyncio.wait_for(websocket.receive_text(), 5)).strip()
        #         self.logger.info("websocket_status_connected", job_id=job_id)
        #
        #         # Verify job exists and send initial status
        #         job = self.job_manager.get_job(job_id)
        #         if not job:
        #             await websocket.send_json({"error": "Job not found", "id": job_id})
        #             await websocket.close(code=1008, reason="Job not found")
        #             return
        #
        #         # Send initial status
        #         status_dict = to_status_response(job).model_dump()
        #         self.logger.info(
        #             "websocket_status_initial", job_id=job_id, status=status_dict
        #         )
        #         await websocket.send_json(status_dict)
        #
        #         # If job already finished, close connection
        #         if job.status in [JobStatus.COMPLETED, JobStatus.SERVICE_ERROR]:
        #             self.logger.info(
        #                 "websocket_status_finished", job_id=job_id, status=job.status
        #             )
        #             await websocket.close(code=1000, reason="Job finished")
        #             return
        #
        #         # Subscribe to job updates via Redis pub/sub with non-blocking timeout
        #         pubsub = self.job_manager.subscribe_job_updates(job_id)
        #         pubsub.connection_pool.connection_kwargs["socket_timeout"] = 1.0
        #
        #         # Listen for updates with timeout to avoid blocking
        #         while True:
        #             # Use get_message with timeout instead of blocking listen()
        #             message = pubsub.get_message(timeout=1.0)
        #
        #             if message and message["type"] == "message":
        #                 try:
        #                     # Parse job update from message
        #                     job_data = json.loads(message["data"])
        #                     job = TranscriptionJob.model_validate(job_data)
        #
        #                     status_dict = to_status_response(job).model_dump()
        #                     self.logger.info(
        #                         "websocket_status_update",
        #                         job_id=job_id,
        #                         status=status_dict,
        #                     )
        #                     await websocket.send_json(status_dict)
        #
        #                     # Stop if job is finished
        #                     if job.status in [
        #                         JobStatus.COMPLETED,
        #                         JobStatus.SERVICE_ERROR,
        #                     ]:
        #                         self.logger.info(
        #                             "websocket_status_finished",
        #                             job_id=job_id,
        #                             status=job.status,
        #                         )
        #                         await websocket.close(code=1000, reason="Job finished")
        #                         break
        #
        #                 except json.JSONDecodeError as e:
        #                     self.logger.error(
        #                         "failed_to_parse_job_update",
        #                         job_id=job_id,
        #                         error=str(e),
        #                     )
        #                     await websocket.send_json(
        #                         {"error": "Invalid job update format", "id": job_id}
        #                     )
        #                 except Exception as e:
        #                     self.logger.error(
        #                         "websocket_status_error", job_id=job_id, error=str(e)
        #                     )
        #                     await websocket.send_json({"error": str(e), "id": job_id})
        #
        #             # Allow other tasks to run
        #             await asyncio.sleep(0.01)
        #
        #     except WebSocketDisconnect:
        #         self.logger.info(
        #             "websocket_status_disconnected",
        #             job_id=job_id if job_id else "unknown",
        #         )
        #     except Exception as e:
        #         self.logger.error("websocket_status_failed", error=str(e))
        #         try:
        #             await websocket.close(code=1011, reason="Server error")
        #         except:
        #             pass
        #     finally:
        #         # Clean up subscription
        #         if pubsub:
        #             try:
        #                 pubsub.close()
        #                 self.logger.debug(
        #                     "pubsub_closed",
        #                     job_id=job_id if "job_id" in locals() else "unknown",
        #                 )
        #             except Exception as e:
        #                 self.logger.error("failed_to_close_pubsub", error=str(e))

        @self.app.get(
            f"{self.path_prefix}/audio/{{job_id}}",
            tags=["files"],
            summary="Get uploaded audio file",
        )
        async def get_audio(job_id: str):
            """Get uploaded audio file for a job.

            Args:
                job_id: Job ID

            Returns:
                Audio file with appropriate content type
            """
            if not self.job_manager or not self.file_handler:
                raise HTTPException(
                    status_code=503,
                    detail="Service unavailable",
                )

            try:
                job = self.job_manager.get_job(job_id)
                if not job:
                    raise JobNotFoundError(job_id)

                # Get the audio file from upload directory
                audio_path = self.file_handler.get_upload_file_path(job_id)
                if not audio_path.exists():
                    raise HTTPException(
                        status_code=404,
                        detail="Audio file not found",
                    )

                return FileResponse(
                    path=audio_path,
                    media_type="audio/wav",
                    filename=audio_path.name,
                    headers={
                        "Content-Disposition": f"attachment; filename={audio_path.name}"
                    },
                )
            except JobNotFoundError as e:
                raise HTTPException(status_code=404, detail=e.message)
            except Exception as e:
                self.logger.error("get_audio_failed", job_id=job_id, error=str(e))
                raise HTTPException(status_code=500, detail="Failed to get audio file")

        @self.app.get(
            f"{self.path_prefix}/result.service/result/{{job_id}}/{{name}}",
            tags=["files"],
            summary="Get result file",
        )
        async def get_result_file(job_id: str, name: str):
            """Get result file for a job.

            Args:
                job_id: Job ID
                name: Result file name

            Returns:
                Result file
            """
            if not self.job_manager or not self.file_handler:
                raise HTTPException(
                    status_code=503,
                    detail="Service unavailable",
                )

            try:
                job = self.job_manager.get_job(job_id)
                if not job:
                    raise JobNotFoundError(job_id)
                if name not in job.available_results:
                    raise HTTPException(
                        status_code=404,
                        detail=f"Result '{name}' not found for job {job_id}",
                    )
                value = None
                if name == Results.RESULT_TXT.value and job.result:
                    value = job.result
                elif name == Results.RESULT_FINAL_TXT.value and job.result:
                    value = job.result
                elif name == Results.LATTICE_RESULT.value and job.lattice_result:
                    value = job.lattice_result
                if value is None:
                    raise HTTPException(
                        status_code=404,
                        detail=f"Result '{name}' is not available yet for job {job_id}",
                    )

                return Response(
                    content=value.encode("utf-8"),
                    media_type="text/plain; charset=utf-8",
                    headers={
                        "Content-Disposition": f"attachment; filename*=utf-8''{quote(name)}"
                    },
                )
            except JobNotFoundError as e:
                raise HTTPException(status_code=404, detail=e.message)
            except HTTPException as e:
                self.logger.error(
                    "get_result_file_failed", job_id=job_id, name=name, error=str(e)
                )
                raise e
            except Exception as e:
                self.logger.error(
                    "get_result_file_failed", job_id=job_id, name=name, error=str(e)
                )
                raise HTTPException(status_code=500, detail="Failed to get result file")

        @self.app.delete(
            f"{self.path_prefix}/clean.service/{{job_id}}",
            response_model=CleanResponse,
            tags=["cleanup"],
            summary="Clean up job",
        )
        async def clean_job(job_id: str) -> CleanResponse:
            """Clean up a specific transcription job.

            Args:
                job_id: Job ID to clean

            Returns:
                CleanResponse with cleanup status
            """
            if not self.job_manager:
                raise HTTPException(
                    status_code=503,
                    detail="Service unavailable: Job manager not initialized",
                )

            try:
                # Verify job exists first
                job = self.job_manager.get_job(job_id)
                if not job:
                    raise JobNotFoundError(job_id)

                # Enqueue delete job
                self.job_manager.enqueue_delete(job_id)
                self.logger.info("delete_job_queued", job_id=job_id)

                return CleanResponse(
                    message=f"Cleanup queued for job {job_id}", cleaned_count=1
                )
            except JobNotFoundError as e:
                raise HTTPException(status_code=404, detail=e.message)
            except RedisConnectionError as e:
                raise HTTPException(status_code=503, detail=e.message)
            except HTTPException as e:
                self.logger.error("clean_job_failed", job_id=job_id, error=str(e))
                raise e
            except Exception as e:
                self.logger.error("clean_job_failed", job_id=job_id, error=str(e))
                raise HTTPException(status_code=500, detail="Cleanup failed")

        @self.app.get(
            f"{self.path_prefix}/transcriber/live",
            tags=["health"],
            summary="Health check",
        )
        async def health_check() -> dict:
            """Check service health.

            Returns:
                Health status
            """
            try:
                if self.job_manager:
                    self.job_manager.redis_conn.ping()
                    return {"status": "healthy", "redis": "connected"}
                return {"status": "initializing", "redis": "not_connected"}
            except Exception as e:
                self.logger.error("health_check_failed", error=str(e))
                return {"status": "unhealthy", "redis": "disconnected"}

    def _setup_exception_handlers(self) -> None:
        """Setup global exception handlers."""

        @self.app.exception_handler(FileTooLargeError)
        async def file_too_large_handler(request, exc: FileTooLargeError):
            """Handle file too large exceptions."""
            self.logger.error("file_too_large", message=exc.message)
            return JSONResponse(
                status_code=413,
                content={
                    "detail": exc.message,
                    "error_code": exc.error_code,
                },
            )

        @self.app.exception_handler(UnsupportedFormatError)
        async def unsupported_format_handler(request, exc: UnsupportedFormatError):
            """Handle unsupported format exceptions."""
            self.logger.error("unsupported_format", message=exc.message)
            return JSONResponse(
                status_code=400,
                content={
                    "detail": exc.message,
                    "error_code": exc.error_code,
                },
            )

        @self.app.exception_handler(TranscriberException)
        async def transcriber_exception_handler(request, exc: TranscriberException):
            """Handle transcriber exceptions."""
            self.logger.error(
                "transcriber_error", error_code=exc.error_code, message=exc.message
            )
            return JSONResponse(
                status_code=400,
                content={
                    "detail": exc.message,
                    "error_code": exc.error_code,
                },
            )

        @self.app.exception_handler(Exception)
        async def general_exception_handler(request, exc: Exception):
            """Handle unexpected exceptions."""
            self.logger.error("unexpected_error", error=str(exc), exc_info=True)
            return JSONResponse(
                status_code=500,
                content={
                    "detail": "An unexpected error occurred",
                    "error_code": "INTERNAL_ERROR",
                },
            )

    def get_app(self) -> FastAPI:
        """Get FastAPI application.

        Returns:
            FastAPI app instance
        """
        return self.app
