import nats
from nats.aio.client import Client
from nats.js import JetStreamContext
from nats.js.api import (
    AckPolicy,
    ConsumerConfig,
    Header,
    RetentionPolicy,
    StreamConfig,
)
from nats.js.errors import BadRequestError

from src.core.config import NatsSettings
from src.infrastructure.persistence import OutboxMessage, Subject


async def _put_stream(jetstream: JetStreamContext, config: StreamConfig) -> None:
    """Creates the stream, or updates it to config when it exists with another one"""
    try:
        await jetstream.add_stream(config)
    except BadRequestError:
        await jetstream.update_stream(config)


async def connect_jetstream(settings: NatsSettings, url: str, name: str) -> Client:
    """Connects to NATS at url as name, trying again until it answers and after every
    disconnect"""
    return await nats.connect(
        url,
        name=name,
        user_credentials=None
        if settings.credentials is None
        else str(settings.credentials),
        max_reconnect_attempts=-1,
    )


async def subscribe_wakes(
    jetstream: JetStreamContext,
    settings: NatsSettings,
    max_deliver: int,
    ack_wait_s: float,
) -> JetStreamContext.PullSubscription:
    """Creates or updates the wakes and runs.started streams and the harness's durable
    wakes consumer, which delivers a wake up to max_deliver times and again when it
    isn't acknowledged within ack_wait_s, and pulls from that consumer"""
    await _put_stream(
        jetstream,
        StreamConfig(
            name=settings.wakes_stream,
            subjects=[Subject.wakes],
            retention=RetentionPolicy.WORK_QUEUE,
            duplicate_window=settings.duplicate_window_s,
        ),
    )
    await _put_stream(
        jetstream,
        StreamConfig(
            name=settings.runs_started_stream,
            subjects=[Subject.runs_started],
            retention=RetentionPolicy.LIMITS,
            max_age=settings.runs_started_max_age.total_seconds(),
            duplicate_window=settings.duplicate_window_s,
        ),
    )
    await jetstream.add_consumer(
        settings.wakes_stream,
        ConsumerConfig(
            name=settings.wakes_consumer,
            durable_name=settings.wakes_consumer,
            filter_subject=Subject.wakes,
            ack_policy=AckPolicy.EXPLICIT,
            max_deliver=max_deliver,
            ack_wait=ack_wait_s,
        ),
    )
    return await jetstream.pull_subscribe_bind(
        durable=settings.wakes_consumer, stream=settings.wakes_stream
    )


async def publish(jetstream: JetStreamContext, message: OutboxMessage) -> None:
    """Publishes the outbox message with its row's id as its Nats-Msg-Id, so JetStream
    drops a republish of it, and waits for JetStream's acknowledgement"""
    await jetstream.publish(
        message.subject,
        message.message.encode(),
        headers={Header.MSG_ID: str(message.id)},
    )
