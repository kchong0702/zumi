from uuid import UUID


class RunsNotTraced(Exception):
    def __init__(self) -> None:
        """Says runs aren't traced, so feedback on them has nowhere to go"""
        super().__init__("Runs are not traced, so feedback can't be recorded")


class TraceNotFound(Exception):
    def __init__(self, run_id: UUID) -> None:
        """Says MLflow holds no trace of the run"""
        super().__init__(f"No trace of run {run_id}")


class MlflowUnreachable(Exception):
    def __init__(self) -> None:
        """Says MLflow didn't answer in time"""
        super().__init__("MLflow didn't answer, so feedback can't be recorded now")
