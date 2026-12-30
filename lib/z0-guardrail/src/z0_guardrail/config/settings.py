from pydantic import BaseModel, ConfigDict


class GuardrailSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    max_entries: int = 40
    """The most entries of the chat the checker reads, the latest"""

    max_text_chars: int = 8_000
    """The most of a user's message the checker reads, its start and its end"""

    max_reply_chars: int = 1_500
    """The most of an agent's reply the checker reads, its end, where it asks"""

    cut: str = "[cut here]"
    """What stands for text the checker isn't shown"""
