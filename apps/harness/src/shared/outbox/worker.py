import asyncio
from collections.abc import Awaitable, Callable, Collection
from contextlib import suppress

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.shared.outbox.enums import Subject
from src.shared.outbox.repository import (
    delete_outbox_message,
    lease_outbox_message,
    update_outbox_message_due,
)
from src.shared.outbox.schemas import OutboxMessageRead


class OutboxWorker:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        subjects: Collection[Subject],
        handle: Callable[[OutboxMessageRead], Awaitable[bool]],
        *,
        heartbeat_s: float,
        dead_after_s: float,
        look_s: float,
        retry_s: float,
        max_attempts: int | None = None,
        slots: asyncio.Semaphore | None = None,
    ) -> None:
        """Hands the outbox's due messages on subjects to handle until it says each is
        done"""
        self._sessions = sessions
        """Sessions on the harness's tables"""

        self._subjects = subjects
        """The subjects of the messages it handles"""

        self._handle = handle
        """Works on one message and says whether it is done"""

        self._heartbeat_s = heartbeat_s
        """How often a message being handled is held for longer"""

        self._dead_after_s = dead_after_s
        """How long a message whose process died waits before another takes it"""

        self._look_s = look_s
        """How often to look for due messages when nothing said one is due"""

        self._retry_s = retry_s
        """How long after a message failed it is tried again"""

        self._max_attempts = max_attempts
        """Most times a message is tried before it is dropped, none for no limit"""

        self._slots = slots
        """What each handle takes while it works, so messages are handled at once while
        one is free; none handles them one at a time"""

        self._due = asyncio.Event()
        """Set when a message may be due before the next look"""

    def notify(self) -> None:
        """Makes it look for due messages now"""
        self._due.set()

    async def _hold(self, message: OutboxMessageRead) -> None:
        """Keeps every other process from taking the message"""
        while True:
            await asyncio.sleep(self._heartbeat_s)
            try:
                await update_outbox_message_due(
                    self._sessions, message, self._dead_after_s
                )
            except Exception:
                structlog.stdlib.get_logger().exception(
                    "holding an outbox message failed", outbox_id=message.id
                )

    async def _work_on(self, message: OutboxMessageRead) -> None:
        """Handles the message, then deletes it when it is done or failed its last
        attempt, or makes it due again"""
        log = structlog.stdlib.get_logger().bind(
            outbox_id=message.id, subject=message.subject, message=message.message
        )
        holding = asyncio.create_task(self._hold(message))
        try:
            done = (
                self._max_attempts is None or message.attempts <= self._max_attempts
            ) and await self._handle(message)
        except Exception:
            log.exception("handling an outbox message failed")
            done = False
        finally:
            holding.cancel()

        if (
            not done
            and self._max_attempts is not None
            and message.attempts >= self._max_attempts
        ):
            log.warning("dropping an outbox message that failed on its last attempt")
            done = True

        try:
            if done:
                await delete_outbox_message(self._sessions, message.id)
            else:
                await update_outbox_message_due(self._sessions, message, self._retry_s)
                asyncio.get_running_loop().call_later(self._retry_s, self.notify)
        except Exception:
            log.exception("settling an outbox message failed")

    async def run(self) -> None:
        """Handles each due message, looking again when told of one or after look_s,
        until cancelled"""
        async with asyncio.TaskGroup() as working:
            while True:
                if self._slots is not None:
                    async with self._slots:
                        pass
                self._due.clear()
                try:
                    message = await lease_outbox_message(
                        self._sessions, self._subjects, self._dead_after_s
                    )
                except Exception:
                    structlog.stdlib.get_logger().exception("reading the outbox failed")
                    message = None

                if message is None:
                    with suppress(TimeoutError):
                        async with asyncio.timeout(self._look_s):
                            await self._due.wait()
                elif self._slots is None:
                    await self._work_on(message)
                else:
                    working.create_task(self._work_on(message))
