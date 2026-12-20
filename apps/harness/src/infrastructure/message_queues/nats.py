import asyncio
from datetime import UTC, datetime

import nats
import structlog
from nats.aio.client import Client
from nats.js import JetStreamContext
from nats.js.api import Header, RetentionPolicy, StreamConfig
from nats.js.errors import BadRequestError, NoStreamResponseError

from src.core.config import NatsSettings
from src.shared.outbox.enums import Subject
from src.shared.outbox.schemas import OutboxMessageRead


async def _put_stream(jetstream: JetStreamContext, config: StreamConfig) -> None:
    """Creates the stream, or updates it to config when it exists with another one"""
    try:
        await jetstream.add_stream(config)
    except BadRequestError:
        await jetstream.update_stream(config)


class NatsMessageQueue:
    def __init__(self, settings: NatsSettings) -> None:
        """Sends messages through NATS JetStream, one stream per subject"""
        self._settings = settings
        """Where NATS is and how each stream keeps its messages"""

        self._client: Client | None = None
        """The connection to NATS, once it answered"""

        self._jetstream: JetStreamContext | None = None
        """JetStream, once its streams are set up"""

    async def _put_streams(self, jetstream: JetStreamContext) -> None:
        """Creates or updates the runs.started and citations.refresh streams"""
        await _put_stream(
            jetstream,
            StreamConfig(
                name=self._settings.runs_started_stream,
                subjects=[Subject.runs_started],
                retention=RetentionPolicy.LIMITS,
                max_age=self._settings.runs_started_max_age.total_seconds(),
                duplicate_window=self._settings.duplicate_window_s,
            ),
        )
        await _put_stream(
            jetstream,
            StreamConfig(
                name=self._settings.citations_refresh_stream,
                subjects=[Subject.citations_refresh],
                retention=RetentionPolicy.WORK_QUEUE,
                duplicate_window=self._settings.duplicate_window_s,
            ),
        )

    @property
    def connected(self) -> bool:
        """Whether JetStream's streams are set up"""
        return self._jetstream is not None

    async def connect(self, name: str) -> None:
        """Connects to NATS as name and sets its streams up, trying again until that
        works and after every disconnect; does nothing without a url"""
        if self._settings.url is None:
            return
        self._client = await nats.connect(
            self._settings.url,
            name=name,
            user_credentials=None
            if self._settings.credentials is None
            else str(self._settings.credentials),
            max_reconnect_attempts=-1,
        )
        jetstream = self._client.jetstream()
        while True:
            try:
                await self._put_streams(jetstream)
                break
            except Exception:
                structlog.stdlib.get_logger().exception("setting NATS up failed")
                await asyncio.sleep(self._settings.relay_s)
        self._jetstream = jetstream

    async def send(self, message: OutboxMessageRead) -> bool:
        """Publishes the message with its id as its Nats-Msg-Id and says whether
        JetStream has it or no longer needs it, setting a missing stream up again"""
        if self._jetstream is None:
            return False
        if (
            message.subject == Subject.runs_started
            and datetime.now(UTC) - message.created_at
            > self._settings.runs_started_max_age
        ):
            return True
        log = structlog.stdlib.get_logger()
        try:
            await self._jetstream.publish(
                message.subject,
                message.message.encode(),
                headers={Header.MSG_ID: str(message.id)},
            )
            return True
        except NoStreamResponseError:
            log.warning(
                "a stream is missing, so it is set up again", subject=message.subject
            )
            await self._put_streams(self._jetstream)
        except Exception:
            log.exception("relaying an outbox message failed", outbox_id=message.id)
        return False

    async def close(self) -> None:
        """Closes the connection to NATS, if any"""
        self._jetstream = None
        if self._client is not None:
            await self._client.close()
