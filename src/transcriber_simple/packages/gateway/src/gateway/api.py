"""REST API endpoints for transcriber service."""

import asyncio
import uuid
from pathlib import Path
from urllib.parse import quote

from common.exceptions import (
    FileTooLargeError,
    JobNotFoundError,
    RedisConnectionError,
    TranscriberException,
    UnsupportedFormatError,
)
from common.logging_config import LoggerMixin, get_logger
from common.models import (
    JobStatus,
    ParamNames,
    Results,
    TranscriptionJob,
)
from common.nats_queue import NatsQueue
from fastapi import (
    FastAPI,
    File,
    Form,
    HTTPException,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import JSONResponse
from starlette.responses import Response

from gateway.config import Settings
from gateway.models import StatusResponse, UploadResponse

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
        recognizedText=job.text,
        text=job.text,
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
        self.nats: NatsQueue | None = None
        self._setup_routes()
        self._setup_exception_handlers()

    def _setup_routes(self) -> None:
        """Setup API routes."""

        self.logger.info("Setting up API routes with path prefix: %s", self.path_prefix)

        @self.app.on_event("startup")
        async def startup():
            """Initialize connections on startup."""
            try:
                self.logger.info("job_manager_initialized")
                self.nats = await NatsQueue(settings=self.settings.nats).startup()
                self.logger.info("api_server_started")
            except Exception as e:
                self.logger.error("failed_to_start_server", error=str(e))
                raise

        @self.app.on_event("shutdown")
        async def shutdown():
            """Cleanup on shutdown."""
            if self.nats:
                await self.nats.close()
            self.logger.info("api_server_shutdown")

        @self.app.post(
            f"{self.path_prefix}/transcriber/upload",
            status_code=202,
            response_model=UploadResponse,
            tags=["transcriber"],
            summary="Upload audio file for transcription",
        )
        async def upload(
            recognizer: str | None = Form(None),
            numberOfSpeakers: int | None = Form(None),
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
            if not self.nats:
                raise HTTPException(
                    status_code=503,
                    detail="Service unavailable: NATS queue not initialized",
                )

            try:
                filename = Path(file.filename or "audio").name
                ext = Path(filename).suffix.lower()
                if not ext or ext not in self.settings.server.allowed_extensions:
                    raise UnsupportedFormatError(ext)
                size = file.size
                if size is None:
                    file.file.seek(0, 2)
                    size = file.file.tell()
                    file.file.seek(0)
                if size == 0:
                    raise HTTPException(status_code=400, detail="Empty file")
                if size > self.settings.server.max_file_size:
                    raise HTTPException(status_code=400, detail="File too large")

                # Generate job ID first
                job_id = str(uuid.uuid4())

                # Stream file directly to upload directory (no memory overhead)
                # FileHandler will check size and format while streaming
                tr_file_name = f"audio{ext}"
                _ = await self.nats.save_audio_file(
                    file=file.file,
                    job_id=job_id,
                    filename=tr_file_name,
                )

                # Create params dict for the job
                params = {"original_file": filename}
                if recognizer:
                    params[ParamNames.RECOGNIZER.value] = recognizer
                if numberOfSpeakers:
                    params[ParamNames.NUMBER_OF_SPEAKERS.value] = numberOfSpeakers

                # Enqueue transcribe job with the same job_id
                await self.nats.start_job(
                    job_id=job_id,
                    file_name=tr_file_name,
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
            try:
                job = await self.nats.get_job(job_id)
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
            final_statuses = {JobStatus.COMPLETED, JobStatus.SERVICE_ERROR}
            if not self.nats:
                await websocket.close(code=1011, reason="Service unavailable")
                return
            await websocket.accept()
            watcher = None
            job_id = None
            try:
                job_id = (await asyncio.wait_for(websocket.receive_text(), 5)).strip()
                self.logger.info("websocket_status_connected", job_id=job_id)

                watcher = await self.nats.watch_job(job_id)

                # first item: the current state. If the key doesn't exist, the first
                # item is the None "caught up" marker.
                first = await watcher.updates(timeout=5)
                if first is None or first.operation in ("DEL", "PURGE"):
                    await websocket.send_json({"error": "Job not found", "id": job_id})
                    await websocket.close(code=1008, reason="Job not found")
                    return

                job = TranscriptionJob.model_validate_json(first.value)
                self.logger.info(
                    "websocket_status_initial", job_id=job_id, status=job.status.value
                )
                await websocket.send_json(to_status_response(job).model_dump())
                if job.error_code is not None or job.status in final_statuses:
                    self.logger.info(
                        "exit_websocket", job_id=job_id, status=job.status.value
                    )
                    await websocket.close(code=1000)
                    return

                async def pump():
                    import nats.errors

                    while True:
                        try:
                            entry = await watcher.updates(timeout=30)
                        except nats.errors.TimeoutError:
                            continue  # no change, keep waiting
                        if entry is None:
                            continue  # marker, not a change
                        if entry.operation in ("DEL", "PURGE"):
                            return  # job was deleted
                        j = TranscriptionJob.model_validate_json(entry.value)
                        self.logger.info(
                            "websocket_status_update",
                            job_id=job_id,
                            status=j.status.value,
                        )
                        await websocket.send_json(to_status_response(j).model_dump())
                        if j.error_code is not None or j.status in final_statuses:
                            self.logger.info(
                                "exit_websocket", job_id=job_id, status=j.status.value
                            )
                            return

                async def watch_client():
                    while True:
                        text = (
                            await websocket.receive_text()
                        )  # raises WebSocketDisconnect
                        self.logger.info("websocket_status_client_message", text=text)

                tasks = [
                    asyncio.create_task(pump()),
                    asyncio.create_task(watch_client()),
                ]
                done, pending = await asyncio.wait(
                    tasks, return_when=asyncio.FIRST_COMPLETED
                )
                for t in pending:
                    t.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                for t in done:
                    t.result()  # re-raise errors / disconnect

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
                if watcher:
                    try:
                        await watcher.stop()
                    except Exception as e:
                        self.logger.error(
                            "failed_to_stop_watcher", job_id=job_id, error=str(e)
                        )

        # async def websocket_status(websocket: WebSocket):
        #     if not self.nats:
        #         await websocket.close(code=1011, reason="Service unavailable")
        #         return
        #     await websocket.accept()
        #     pubsub = None
        #     job_id = None
        #     try:
        #         job_id = (await asyncio.wait_for(websocket.receive_text(), 5)).strip()
        #         self.logger.info("websocket_status_connected", job_id=job_id)
        #
        #         # subscribe FIRST, then read current state (sync calls, run in threads)
        #         pubsub = await asyncio.to_thread(
        #             self.job_manager.subscribe_job_updates, job_id
        #         )
        #         job = await asyncio.to_thread(self.job_manager.get_job, job_id)
        #         if not job:
        #             await websocket.send_json({"error": "Job not found", "id": job_id})
        #             await websocket.close(code=1008, reason="Job not found")
        #             return
        #
        #         self.logger.info(
        #             "websocket_status_initial", job_id=job_id, status=job.status.value
        #         )
        #         await websocket.send_json(to_status_response(job).model_dump())
        #
        #         if job.status in (JobStatus.COMPLETED, JobStatus.SERVICE_ERROR):
        #             self.logger.info(
        #                 "exit_websocket", job_id=job_id, status=job.status.value
        #             )
        #             await websocket.close(code=1000)
        #             return
        #
        #         async def pump():
        #             last_msg = None
        #             while True:
        #                 msg = await asyncio.to_thread(
        #                     pubsub.get_message,
        #                     ignore_subscribe_messages=True,
        #                     timeout=5.0,
        #                 )
        #                 if msg is None:
        #                     # fallback in case a pub/sub message was missed
        #                     j = await asyncio.to_thread(
        #                         self.job_manager.get_job, job_id
        #                     )
        #                     if j is None:
        #                         return
        #                 else:
        #                     j = TranscriptionJob.model_validate(json.loads(msg["data"]))
        #
        #                 if last_msg == j:
        #                     self.logger.info(
        #                         "websocket_status_update skip (same)",
        #                         job_id=job_id,
        #                         status=j.status.value,
        #                     )
        #                     continue
        #                 last_msg = j
        #                 self.logger.info(
        #                     "websocket_status_update",
        #                     job_id=job_id,
        #                     status=j.status.value,
        #                 )
        #                 await websocket.send_json(to_status_response(j).model_dump())
        #                 if j.status in (JobStatus.COMPLETED, JobStatus.SERVICE_ERROR):
        #                     self.logger.info(
        #                         "exit_websocket", job_id=job_id, status=j.status.value
        #                     )
        #                     return
        #
        #         async def watch_client():
        #             while True:
        #                 text = (
        #                     await websocket.receive_text()
        #                 )  # raises WebSocketDisconnect
        #                 self.logger.info("websocket_status_initial", text=text)
        #
        #         tasks = [
        #             asyncio.create_task(pump()),
        #             asyncio.create_task(watch_client()),
        #         ]
        #         done, pending = await asyncio.wait(
        #             tasks, return_when=asyncio.FIRST_COMPLETED
        #         )
        #         for t in pending:
        #             t.cancel()
        #         for t in done:
        #             t.result()
        #
        #         self.logger.info("exit_websocket", job_id=job_id)
        #
        #         await websocket.close(code=1000, reason="Job finished")
        #
        #     except WebSocketDisconnect:
        #         self.logger.info("websocket_status_disconnected", job_id=job_id)
        #     except Exception as e:
        #         self.logger.error(
        #             "websocket_status_failed", job_id=job_id, error=str(e)
        #         )
        #         try:
        #             await websocket.close(code=1011)
        #         except Exception:
        #             pass
        #     finally:
        #         if pubsub:
        #             try:
        #
        #                 def unsubscribe_and_close():
        #                     pubsub.unsubscribe()
        #                     pubsub.close()
        #                     self.logger.info("closed pubsub", job_id=job_id)
        #
        #                 await asyncio.to_thread(unsubscribe_and_close)
        #             except Exception as e:
        #                 self.logger.error(
        #                     "failed_to_close_pubsub", job_id=job_id, error=str(e)
        #                 )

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
            if not self.nats:
                raise HTTPException(
                    status_code=503,
                    detail="Service unavailable",
                )

            try:
                job = await self.nats.get_job(job_id)
                if not job:
                    raise JobNotFoundError(job_id)
                if not job.available_results or name not in job.available_results:
                    raise HTTPException(
                        status_code=404,
                        detail=f"Result '{name}' not found for job {job_id}",
                    )
                res_name = Results(name)
                if res_name not in Results:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Invalid result name '{name}'",
                    )
                value = await self.nats.get_txt(job_id, res_name)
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
            response_model=str,
            tags=["cleanup"],
            summary="Clean up job",
        )
        async def clean_job(job_id: str) -> str:
            """Clean up a specific transcription job.

            Args:
                job_id: Job ID to clean

            Returns:
                CleanResponse with cleanup status
            """
            if not self.nats:
                raise HTTPException(
                    status_code=503,
                    detail="Service unavailable: NATS not initialized",
                )

            try:
                # Enqueue delete job
                await self.nats.delete(job_id)
                self.logger.info("deleted job queued", job_id=job_id)

                return "OK"

            except JobNotFoundError as e:
                raise HTTPException(status_code=404, detail=e.message)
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
        async def health_check() -> JSONResponse:
            """Check service health.

            Returns:
                Health status
            """
            try:
                if self.nats and await self.nats.connected():
                    return JSONResponse(
                        {"status": "healthy", "nats": "connected"}, status_code=200
                    )
                return JSONResponse(
                    {"status": "initializing", "nats": "not_connected"}, status_code=200
                )
            except Exception as e:
                self.logger.error("health_check_failed", error=str(e))
                return JSONResponse(
                    {"status": "unhealthy", "nats": "disconnected"}, status_code=503
                )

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
