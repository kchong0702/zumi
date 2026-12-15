class JudgeNotConfigured(Exception):
    def __init__(self, name: str) -> None:
        """Says config.toml has no [[judges]] table of that name"""
        super().__init__(f"config.toml has no [[judges]] named {name}")


class JudgeUnreachable(Exception):
    def __init__(self, name: str) -> None:
        """Says the judge's glm model has no gateway to go through"""
        super().__init__(
            f"judge {name} runs a glm model: set its base_url or AIGW_BASE_URL"
        )


class JudgeUnkeyed(Exception):
    def __init__(self, name: str) -> None:
        """Says the online judge's MLflow AI Gateway endpoint has no gateway or key to
        reach its model with"""
        super().__init__(
            f"judge {name} grades online: set AIGW_BASE_URL and AIGW_API_KEY"
        )


class TrialUntraced(Exception):
    def __init__(self, run_id: str) -> None:
        """Says MLflow never got the trace of the trial's run"""
        super().__init__(f"MLflow has no trace of the eval run {run_id}")


class EvalsSignedOut(Exception):
    def __init__(self) -> None:
        """Says the eval commands have no realm client to sign in to the harness as"""
        super().__init__(
            "set [evals] token_url, EVALS_CLIENT_ID and EVALS_CLIENT_SECRET to ask "
            "the harness"
        )


class TooFewLabels(Exception):
    def __init__(self, name: str, labels: int, needed: int) -> None:
        """Says how many labels the judge has and needs to be calibrated"""
        super().__init__(
            f"judge {name} has {labels} labels; calibrating it needs {needed}"
        )
