from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class AnswerRating(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    rating: Literal["up", "down"]
    """Whether the user found the run's answer helpful"""

    comment: str | None = Field(default=None, min_length=1)
    """What the user says about the answer, at most [evals] max_comment_chars
    characters"""
