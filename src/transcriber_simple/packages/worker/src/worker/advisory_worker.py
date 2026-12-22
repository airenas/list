"""Handle JetStream maximum-delivery advisories for job messages."""

import asyncio
import json

import nats.errors
from common.logging_config import LoggerMixin
from common.models import QueueName, StreamName
from common.nats_queue import ACK_WAIT, NatsQueue
from common.worker.config import Settings
from nats.js.api import ConsumerConfig
from nats.js.errors import NotFoundError

MAX_DELIVERIES_SUBJECT = "$JS.EVENT.ADVISORY.CONSUMER.MAX_DELIVERIES.JOBS.*"
MAX_DELIVERIES_TYPE = "io.nats.jetstream.advisory.v1.max_deliver"


class AdvisoryWorker(LoggerMixin):
    """Consume advisories durably, retrying until the job is updated."""

    def __init__(self, settings: Settings, nats_: NatsQueue, name: str):
        self.settings = settings
        self.nats = nats_
        self.name = name

    async def initialize(self) -> None:
        pass

    async def run(self, stop: asyncio.Event) -> None:
        sub = await self.nats.js.pull_subscribe(
            MAX_DELIVERIES_SUBJECT,
            durable=self.name,
            stream=StreamName.ADVISORIES.value,
            config=ConsumerConfig(ack_wait=ACK_WAIT, max_deliver=-1),
        )
        self.logger.info("advisory_worker_started", durable=self.name)
        try:
            while not stop.is_set():
                try:
                    messages = await sub.fetch(1, timeout=2)
                except nats.errors.TimeoutError:
                    continue
                except Exception:
                    self.logger.exception("advisory_fetch_failed")
                    await asyncio.sleep(1)
                    continue

                for msg in messages:
                    try:
                        if await self._handle(msg):
                            await msg.nak(
                                delay=max(1, self.settings.worker.retry_delay)
                            )
                        else:
                            await msg.ack_sync()
                    except Exception:
                        self.logger.exception("advisory_acknowledgement_failed")
        finally:
            await sub.unsubscribe()
            self.logger.info("advisory_worker_stopped", durable=self.name)

    async def _handle(self, msg) -> bool:
        """Process an advisory and return whether it should be retried."""
        log = self.logger.bind(
            advisory_subject=msg.subject,
            advisory_sequence=msg.metadata.sequence.stream,
        )
        try:
            try:
                advisory = json.loads(msg.data)
            except (json.JSONDecodeError, UnicodeDecodeError):
                log.error("advisory_invalid_json")
                return False
            if (
                not isinstance(advisory, dict)
                or advisory.get("type") != MAX_DELIVERIES_TYPE
                or advisory.get("stream") != StreamName.JOBS.value
                or type(advisory.get("stream_seq")) is not int
                or advisory["stream_seq"] <= 0
                or not isinstance(advisory.get("consumer"), str)
                or not advisory["consumer"]
            ):
                log.error("advisory_invalid_data", advisory=advisory)
                return False

            sequence = advisory["stream_seq"]
            try:
                original = await self.nats.js.get_msg(
                    StreamName.JOBS.value, seq=sequence
                )
            except NotFoundError:
                log.warning("exhausted_message_not_found", sequence=sequence)
                return False

            if original.subject not in QueueName.all():
                log.error(
                    "unexpected_job_subject",
                    sequence=sequence,
                    subject=original.subject,
                )
                return False
            try:
                job_id = original.data.decode()
            except UnicodeDecodeError:
                log.error("invalid_job_id_encoding", sequence=sequence)
                return False
            if not job_id:
                log.error("missing_job_id", sequence=sequence)
                return False

            error = await self.nats.get_tmp_error(job_id)
            if not error:
                error = (
                    f"Delivery limit exceeded for {original.subject} "
                    f"(consumer {advisory['consumer']})"
                )
            await self.nats.set_exhausted_job_error(job_id, error)
            await self.nats.js.delete_msg(StreamName.JOBS.value, sequence)
        except Exception:
            log.exception("advisory_processing_failed")
            return True
        return False
