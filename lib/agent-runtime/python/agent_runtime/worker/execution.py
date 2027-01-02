import asyncio
import logging

from agent_runtime.errors import RunDrained, RunFailed, RunInterrupted, RunLost
from agent_runtime.generated.run.v1 import run_pb2
from agent_runtime.generated.worker.v1 import dispatch_pb2, worker_service_pb2
from agent_runtime.worker.context import RunContext, current_run_var
from agent_runtime.worker.dispatch import Dispatch
from agent_runtime.worker.handler import RunHandler

logger = logging.getLogger(__name__)


def _finish(
    status: run_pb2.RunStatus,
    *,
    error_code: str | None = None,
    error: str | None = None,
    result: bytes | None = None,
) -> dispatch_pb2.ReleaseRun:
    """The release that ends the run with the status"""
    return dispatch_pb2.ReleaseRun(
        finish=dispatch_pb2.Finish(
            status=status, error_code=error_code, error=error, result=result
        )
    )


async def _run(handler: RunHandler, ctx: RunContext) -> dispatch_pb2.ReleaseRun:
    """Run the handler and return the release its end calls for"""
    current_run_var.set(ctx)
    timeout = asyncio.timeout(handler.timeout.total_seconds())
    try:
        async with timeout:
            result = await handler.run(ctx)
    except RunInterrupted as interrupted:
        return _finish(run_pb2.RUN_STATUS_INTERRUPTED, result=interrupted.result)
    except RunFailed as failed:
        return _finish(
            run_pb2.RUN_STATUS_ERROR,
            error_code=failed.code,
            error=failed.message,
            result=failed.result,
        )
    except RunDrained:
        return dispatch_pb2.ReleaseRun(requeue=dispatch_pb2.Requeue())
    except Exception as error:
        if timeout.expired():
            return _finish(run_pb2.RUN_STATUS_ERROR, error_code="timeout")
        if isinstance(error, handler.retry_on):
            logger.warning(
                "run %s failed and goes back to the queue",
                ctx.run.run_id,
                exc_info=True,
            )
            return dispatch_pb2.ReleaseRun(retry=dispatch_pb2.Retry())
        logger.exception("run %s failed", ctx.run.run_id)
        return _finish(run_pb2.RUN_STATUS_ERROR, error_code="unhandled")
    return _finish(run_pb2.RUN_STATUS_SUCCESS, result=result)


async def _end(
    task: asyncio.Task[dispatch_pb2.ReleaseRun], dispatch: Dispatch
) -> dispatch_pb2.ReleaseRun | None:
    """The run's release once its handler is done, or None when the run is lost"""
    await asyncio.wait([task])
    if dispatch.lost:
        return None
    if not task.cancelled():
        return task.result()
    if dispatch.cancel_reason is not None:
        return _finish(run_pb2.RUN_STATUS_CANCELLED)
    logger.error(
        "a run's handler was cancelled without a CancelRequested from the runtime"
    )
    return _finish(run_pb2.RUN_STATUS_ERROR, error_code="unhandled")


async def execute(handler: RunHandler, ctx: RunContext, dispatch: Dispatch) -> None:
    """Run the handler on its run and release the run"""
    task = asyncio.create_task(_run(handler, ctx))
    writer = asyncio.create_task(dispatch.write())
    reader = asyncio.create_task(dispatch.read(task))
    try:
        release = await _end(task, dispatch)
        if release is not None:
            await dispatch.send(worker_service_pb2.DispatchRequest(release_run=release))
            await reader
    except RunLost:
        pass
    finally:
        task.cancel()
        writer.cancel()
        reader.cancel()
