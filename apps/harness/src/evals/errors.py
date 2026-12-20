from uuid import UUID


class JudgeNotConfigured(Exception):
    def __init__(self, name: str) -> None:
        """Says config.toml has no [[judges]] table of that name"""
        super().__init__(f"config.toml has no [[judges]] named {name}")


class EvalsModelUnset(Exception):
    def __init__(self) -> None:
        """Says the eval commands have no model to judge or draft with"""
        super().__init__(
            "set EVALS_MODEL_BASE_URL, EVALS_MODEL_API_KEY and EVALS_MODEL_NAME"
        )


class TrialUntraced(Exception):
    def __init__(self, run_id: UUID) -> None:
        """Says MLflow never got the trace of the trial's run"""
        super().__init__(f"MLflow has no trace of the eval run {run_id}")


class EvalsSignedOut(Exception):
    def __init__(self) -> None:
        """Says the eval commands have no Keycloak client to sign in to the harness as"""
        super().__init__(
            "set EVALS_KEYCLOAK_CLIENT_ID and EVALS_KEYCLOAK_CLIENT_SECRET to ask the harness"
        )


class TooFewLabels(Exception):
    def __init__(self, name: str, labels: int, needed: int) -> None:
        """Says how many labels the judge has and needs to be calibrated"""
        super().__init__(
            f"judge {name} has {labels} labels; calibrating it needs {needed}"
        )
