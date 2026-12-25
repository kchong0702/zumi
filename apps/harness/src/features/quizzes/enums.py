from enum import StrEnum


class QuizType(StrEnum):
    quick = "quick"
    """One multiple-choice question after an answer"""

    full = "full"
    """A quiz the user asked for"""


class QuestionFormat(StrEnum):
    multiple_choice = "multiple_choice"
    """The user picks one option, marked by code"""

    free_text = "free_text"
    """The user answers in their own words, marked by a model"""
