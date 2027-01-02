import asyncio
from contextvars import ContextVar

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


current_run_var: ContextVar[RunContext | None] = ContextVar("current_run", default=None)


def current_run() -> RunContext | None:
    """The run whose handler is running, or None outside a run"""
    return current_run_var.get()
