from src.features.quizzes.quizzes import (
    ChoiceQuestion,
    OpenQuestion,
    Option,
    sound_failures,
)


def _choice(*options: tuple[str, bool]) -> ChoiceQuestion:
    return ChoiceQuestion(
        kind="choice",
        question="What runs in a pod?",
        options=[Option(text=text, correct=correct) for text, correct in options],
        citations="[src_aaaaaaaaaaaa:1]",
    )


def test_a_sound_quiz_has_one_correct_option_per_question_and_no_repeats():
    assert sound_failures([_choice(("Containers", True), ("VMs", False))], False) == []
    assert sound_failures(
        [
            _choice(("Containers", True), ("containers ", True)),
            _choice(("A", False), ("B", False)),
        ],
        False,
    ) == [
        "Question 1 has 2 correct options; give it exactly one.",
        "Question 2 has 0 correct options; give it exactly one.",
        "Question 1 repeats an option; make every option different.",
    ]


def test_a_check_is_one_choice_question():
    open_question = OpenQuestion(
        kind="open",
        question="Why pods?",
        reference_answer="They group containers.",
        citations="[src_aaaaaaaaaaaa:1]",
    )
    assert sound_failures([open_question], True) == ["A check is one choice question."]
    assert sound_failures([_choice(("A", True), ("B", False))], True) == []
