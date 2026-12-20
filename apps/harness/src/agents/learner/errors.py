class QuizNotFound(Exception):
    def __init__(self, quiz_id: str) -> None:
        """The user has no quiz quiz_id"""
        super().__init__(f"There is no quiz {quiz_id}.")


class QuizAlreadyMarked(Exception):
    def __init__(self, quiz_id: str) -> None:
        """Quiz quiz_id's answers were marked before"""
        super().__init__(f"Quiz {quiz_id} was already answered.")


class QuizAnswersInvalid(Exception):
    def __init__(self, reason: str) -> None:
        """The answers given don't fit the quiz, for reason"""
        super().__init__(reason)
