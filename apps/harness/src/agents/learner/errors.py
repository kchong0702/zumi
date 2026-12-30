from collections.abc import Sequence


class QuizNotFound(Exception):
    def __init__(self, quiz_id: str) -> None:
        """The user has no quiz quiz_id"""
        super().__init__(f"There is no quiz {quiz_id}.")


class QuizAlreadyMarked(Exception):
    def __init__(self, quiz_id: str, unanswered: Sequence[int]) -> None:
        """An answer to a question of quiz quiz_id was marked before, when only the
        questions numbered unanswered had none"""
        super().__init__(
            f"Some of these questions of quiz {quiz_id} were already answered. "
            f"Only these have no answer yet: {', '.join(map(str, unanswered))}."
            if unanswered
            else f"Quiz {quiz_id} was already answered."
        )


class QuizAnswersInvalid(Exception):
    def __init__(self, reason: str) -> None:
        """The answers given don't fit the quiz, for reason"""
        super().__init__(reason)
