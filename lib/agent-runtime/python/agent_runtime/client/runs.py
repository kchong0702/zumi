import asyncio
from collections.abc import AsyncGenerator, Sequence
from contextlib import aclosing
from datetime import datetime
from uuid import UUID

import grpc

from agent_runtime.enums import MultitaskStrategy, RunStatus
from agent_runtime.generated.run.v1 import run_service_pb2, run_service_pb2_grpc
from agent_runtime.rpc.errors import refusals
from agent_runtime.rpc.tracing import traceparent
from agent_runtime.schemas import (
    CreatedRunRead,
    RunEndRead,
    RunEventRead,
    RunPageRead,
    RunRead,
    RunStatusRead,
)


class RunsClient:
    def __init__(self, channel: grpc.aio.Channel) -> None:
        """Call the runtime's RunService over the channel"""
        self._stub = run_service_pb2_grpc.RunServiceStub(channel)

    async def create(
        self,
        thread_id: UUID,
        graph_id: str,
        *,
        run_id: UUID,
        input: bytes,
        multitask_strategy: MultitaskStrategy = MultitaskStrategy.enqueue,
        yields: bool = False,
        interrupted_by: UUID | None = None,
    ) -> CreatedRunRead:
        """Create the run on the thread, or return the run that already has its id"""
        with refusals():
            response = await self._stub.CreateRun(
                run_service_pb2.CreateRunRequest(
                    run_id=str(run_id),
                    thread_id=str(thread_id),
                    graph_id=graph_id,
                    input=input,
                    multitask_strategy=f"MULTITASK_STRATEGY_{multitask_strategy.upper()}",
                    yields=yields,
                    interrupted_by=str(interrupted_by) if interrupted_by else None,
                ),
                metadata=traceparent(),
            )
        return CreatedRunRead(
            run=RunRead.from_proto(response.run), created=response.created
        )

    async def get(self, run_id: UUID) -> RunRead:
        """The run with the id"""
        with refusals():
            response = await self._stub.GetRun(
                run_service_pb2.GetRunRequest(run_id=str(run_id)),
                metadata=traceparent(),
            )
        return RunRead.from_proto(response.run)

    async def get_input(self, run_id: UUID) -> bytes:
        """The input the run was created or updated with"""
        with refusals():
            response = await self._stub.GetRun(
                run_service_pb2.GetRunRequest(run_id=str(run_id), include_input=True),
                metadata=traceparent(),
            )
        return response.input

    async def list(
        self,
        *,
        thread_ids: Sequence[UUID] = (),
        run_ids: Sequence[UUID] = (),
        statuses: Sequence[RunStatus] = (),
        graph_ids: Sequence[str] = (),
        created_before: datetime | None = None,
        latest_per_thread: bool = False,
        page_size: int | None = None,
        page_token: str | None = None,
    ) -> RunPageRead:
        """One page of the runs that match every filter given, newest first"""
        request = run_service_pb2.ListRunsRequest(
            thread_ids=[str(thread_id) for thread_id in thread_ids],
            run_ids=[str(run_id) for run_id in run_ids],
            statuses=[f"RUN_STATUS_{status.upper()}" for status in statuses],
            graph_ids=graph_ids,
            latest_per_thread=latest_per_thread,
            page_size=page_size or 0,
            page_token=page_token or "",
        )
        if created_before:
            request.created_before.FromDatetime(created_before)
        with refusals():
            response = await self._stub.ListRuns(request, metadata=traceparent())
        return RunPageRead(
            runs=[RunRead.from_proto(run) for run in response.runs],
            next_page_token=response.next_page_token or None,
        )

    async def update(self, run_id: UUID, *, input: bytes) -> RunRead:
        """Replace the input of the queued run"""
        with refusals():
            response = await self._stub.UpdateRun(
                run_service_pb2.UpdateRunRequest(run_id=str(run_id), input=input),
                metadata=traceparent(),
            )
        return RunRead.from_proto(response.run)

    async def send_now(self, run_id: UUID) -> RunRead:
        """Move the queued run to the front and stop the thread's active run"""
        with refusals():
            response = await self._stub.SendRunNow(
                run_service_pb2.SendRunNowRequest(run_id=str(run_id)),
                metadata=traceparent(),
            )
        return RunRead.from_proto(response.run)

    async def cancel(self, run_id: UUID, *, queued_only: bool = False) -> RunRead:
        """Cancel the run, or with queued_only only while it is queued"""
        with refusals():
            response = await self._stub.CancelRun(
                run_service_pb2.CancelRunRequest(
                    run_id=str(run_id), queued_only=queued_only
                ),
                metadata=traceparent(),
            )
        return RunRead.from_proto(response.run)

    async def join_stream(
        self,
        run_id: UUID,
        *,
        last_event_id: int = 0,
        cancel_on_disconnect: bool = False,
    ) -> AsyncGenerator[RunStatusRead | RunEventRead | RunEndRead]:
        """The run's status, its events after last_event_id, then its end"""
        call = self._stub.StreamRun(
            run_service_pb2.StreamRunRequest(
                run_id=str(run_id), after_event_id=last_event_id
            ),
            metadata=traceparent(),
        )
        ended = False
        try:
            with refusals():
                async for frame in call:
                    match frame.WhichOneof("frame"):
                        case "status":
                            yield RunStatusRead.from_proto(frame.status)
                        case "event":
                            yield RunEventRead.from_proto(frame.event)
                        case "end":
                            ended = True
                            yield RunEndRead.from_proto(frame.end)
        finally:
            call.cancel()
            if cancel_on_disconnect and not ended:
                await asyncio.shield(self.cancel(run_id))

    async def join(self, run_id: UUID) -> RunRead:
        """Wait for the run to end and return it"""
        async with aclosing(
            self.join_stream(run_id, last_event_id=2**63 - 1)
        ) as frames:
            async for frame in frames:
                if isinstance(frame, RunEndRead):
                    return frame.run
        raise RuntimeError("the run's stream closed before its end")
