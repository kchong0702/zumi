from z0_guardrail import Mode

from src.agents.middlewares import ForceToolContext


class ZumiContext(ForceToolContext):
    approvals: Mode = Mode.AUTO
    """When the user wants to be asked before Zumi changes something"""

    always_allowed_tools: tuple[str, ...] = ()
    """The tools the user lets Zumi call without asking"""
