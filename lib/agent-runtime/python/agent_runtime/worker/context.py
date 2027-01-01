import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

from agent_runtime.generated.checkpoint.v1 import checkpoint_pb2, write_pb2
from agent_runtime.generated.run.v1 import event_pb2
from agent_runtime.generated.worker.v1 import dispatch_pb2, worker_service_pb2
from agent_runtime.schemas import RunRead, TakenRunRead
from agent_runtime.worker.dispatch import Dispatch


class RunContext:
    def __init__(
        self,
        acquired: dispatch_pb2.RunAcquired,
        dispatch: Dispatch,
        draining: asyncio.Event,
    ) -> None:
        """Give a handler its run"""
        self.run = RunRead.from_proto(acquired.run)
        self.input = acquired.input
        self.resuming = acquired.resuming
        self.steered = [TakenRunRead.from_proto(run) for run in acquired.steered]
        self.draining = draining
        self._dispatch = dispatch

    async def emit(self, type: str, payload: bytes) -> None:
        """Add an event to the run's stream"""
        event = event_pb2.Event(type=type, payload=payload)
        await self._dispatch.send(
            worker_service_pb2.DispatchRequest(
                publish_events=dispatch_pb2.PublishEvents(events=[event])
            )
        )

    async def take_steers(self) -> list[TakenRunRead]:
        """Take the input of the steer runs queued on the run's thread"""
        response = await self._dispatch.ask(
            worker_service_pb2.DispatchRequest(take_steers=dispatch_pb2.TakeSteers())
        )
        return [TakenRunRead.from_proto(run) for run in response.steers_taken.runs]

    async def save(
        self, message: checkpoint_pb2.PutCheckpoint | write_pb2.PutWrites
    ) -> None:
        """Save a checkpoint or its writes with the events emitted before it"""
        if isinstance(message, checkpoint_pb2.PutCheckpoint):
            await self._dispatch.ask(
                worker_service_pb2.DispatchRequest(put_checkpoint=message)
            )
        else:
            await self._dispatch.ask(
                worker_service_pb2.DispatchRequest(put_writes=message)
            )


_contexts: dict[UUID, RunContext] = {}


def find_run(run_id: UUID) -> RunContext | None:
    """The context of the run if this process is running it"""
    return _contexts.get(run_id)


@contextmanager
def registered(ctx: RunContext) -> Iterator[None]:
    """Keep the run's context in this process while the block runs"""
    _contexts[ctx.run.run_id] = ctx
    try:
        yield
    finally:
        if _contexts.get(ctx.run.run_id) is ctx:
            del _contexts[ctx.run.run_id]
