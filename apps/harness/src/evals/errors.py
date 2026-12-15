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
