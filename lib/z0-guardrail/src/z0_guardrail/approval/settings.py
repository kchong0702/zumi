from pydantic import BaseModel, ConfigDict, Field


class ApprovalCheckSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    max_entries: int = Field(default=40, gt=0)
    """The most entries of the chat the checker reads, the latest"""

    max_text_chars: int = Field(default=8_000, ge=2)
    """The most of a user's message the checker reads, its start and its end"""

    max_reply_chars: int = Field(default=1_500, gt=0)
    """The most of an agent's reply the checker reads, its end, where it asks"""

    cut: str = "[cut here]"
    """What stands for text the checker isn't shown"""
