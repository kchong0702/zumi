import asyncio
import gc
import time
from itertools import pairwise

import pytest

from src.infrastructure.sources import claims, result_values

SOURCE = "src_7f3a9c2e81b4"


def _found(answer: str) -> list[tuple[str, list[str], tuple[str, ...]]]:
    return [
        (
            claim.text,
            [citation.written for citation in claim.citations],
            claim.stray_ids,
        )
        for claim in claims(answer)
    ]


def test_each_sentence_is_a_claim_with_the_citations_written_in_it():
    answer = (
        f"Pods run containers [{SOURCE}:2]. Dr. Smith wrote one in 2015 "
        f"[{SOURCE}:3-4]!\n\n- They share a network.\n"
    )

    assert _found(answer) == [
        (f"Pods run containers [{SOURCE}:2].", [f"[{SOURCE}:2]"], ()),
        (f"Dr. Smith wrote one in 2015 [{SOURCE}:3-4]!", [f"[{SOURCE}:3-4]"], ()),
        ("- They share a network.", [], ()),
    ]


def test_a_citation_opening_a_sentence_belongs_to_the_sentence_before_it():
    assert _found(f"Pods run containers. [{SOURCE}:2] They share a network.") == [
        (f"Pods run containers. [{SOURCE}:2]", [f"[{SOURCE}:2]"], ()),
        ("They share a network.", [], ()),
    ]


def test_a_line_that_is_only_citations_belongs_to_the_claim_before_it():
    answer = f"- Pods run containers.\n  [{SOURCE}:2] [{SOURCE}:3]\n\nThey share one."

    assert _found(answer) == [
        (
            f"- Pods run containers.\n  [{SOURCE}:2] [{SOURCE}:3]",
            [f"[{SOURCE}:2]", f"[{SOURCE}:3]"],
            (),
        ),
        ("They share one.", [], ()),
    ]


def test_a_fenced_code_block_is_one_claim():
    answer = f"A pod:\n```yaml\nkind: Pod\nname: web\n```\n[{SOURCE}:8]\nDone."

    assert _found(answer) == [
        ("A pod:", [], ()),
        (
            f"```yaml\nkind: Pod\nname: web\n```\n[{SOURCE}:8]",
            [f"[{SOURCE}:8]"],
            (),
        ),
        ("Done.", [], ()),
    ]


def test_a_fenced_code_block_indented_in_a_list_item_is_one_claim():
    answer = (
        f"1. A pod:\n\n    ~~~\n    x = 1. y = 2.\n    ~~~\n    [{SOURCE}:8]\n2. Done."
    )

    assert _found(answer) == [
        ("1. A pod:", [], ()),
        (f"~~~\n    x = 1. y = 2.\n    ~~~\n    [{SOURCE}:8]", [f"[{SOURCE}:8]"], ()),
        ("2. Done.", [], ()),
    ]


def test_a_source_id_outside_a_well_formed_citation_is_a_stray():
    assert _found(f"See [src_7f3a:2], [{SOURCE}:1,2] and {SOURCE}.") == [
        (
            f"See [src_7f3a:2], [{SOURCE}:1,2] and {SOURCE}.",
            [],
            ("[src_7f3a:2]", f"[{SOURCE}:1,2]", SOURCE),
        )
    ]


def test_words_that_only_start_like_a_source_id_and_code_and_links_are_not_strays():
    answer = (
        f"Set `src_dir` and `{SOURCE}`, import src_utils, and read "
        f"https://e.org/src_files/{SOURCE}.md [{SOURCE}:2]."
    )

    assert _found(answer) == [(answer, [f"[{SOURCE}:2]"], ())]


def test_a_sentence_never_ends_inside_a_web_address():
    first = f"Read https://e.org/a?b=1&c=2 now [{SOURCE}:2]."
    answer = f"{first} It is at https://e.org/x?y=1"

    assert [answer[: claim.end] for claim in claims(answer)] == [first, answer]


def test_a_claim_ends_where_its_text_ends_in_the_answer():
    answer = f"Pods run containers [{SOURCE}:2].   \nThey share a network."

    assert [answer[: claim.end] for claim in claims(answer)] == [
        f"Pods run containers [{SOURCE}:2].",
        answer,
    ]


def test_a_broken_citation_right_after_a_link_is_a_stray():
    for answer in (
        "See [the guide](https://x.com/guide)[src_7f3a:2].",
        "See (https://x.com/r,[src_7f3a:4]).",
        "See <https://x.com/r>[src_7f3a:4].",
    ):
        assert _found(answer)[0][2] != (), answer


def test_a_citation_right_after_a_link_counts():
    answer = f"See [the guide](https://x.com/guide)[{SOURCE}:2]."

    assert _found(answer) == [(answer, [f"[{SOURCE}:2]"], ())]


def test_a_bracket_written_like_a_citation_in_any_form_is_a_stray():
    for written in (
        "[src_7F3A9C2E81B4:1]",
        "[SRC_7f3a9c2e81b4:1]",
        "[src_x:0]",
        "[src_7f3a9c2e81b4]",
        "\uff3bsrc_7f3a9c2e81b4:1\uff3d",
        "[Src_7f3a9c2e81b4:1\uff3d",
    ):
        assert _found(f"Pods run containers {written}.")[0][2] == (written,), written


def test_a_citation_written_in_inline_code_or_fenced_code_is_not_one():
    answer = f"Write `[{SOURCE}:2]` like so.\n```\n[{SOURCE}:3] src_7f3a9c2e81b4\n```"

    assert _found(answer) == [
        (f"Write `[{SOURCE}:2]` like so.", [], ()),
        (f"```\n[{SOURCE}:3] src_7f3a9c2e81b4\n```", [], ()),
    ]


def test_a_source_id_in_fenced_code_is_not_a_stray():
    answer = "```\nsrc_7f3a9c2e81b4 [src_7f3a:2]\n```"

    assert _found(answer) == [(answer, [], ())]


def test_a_backslash_escapes_a_backtick_outside_inline_code_only():
    assert _found(f"Pods run \\`[{SOURCE}:2]` here.")[0][1] == [f"[{SOURCE}:2]"]
    assert _found(f"Pods run \\``[{SOURCE}:2]\\` here.")[0][1] == []


async def test_other_tasks_keep_running_while_inline_code_of_many_lengths_is_found():
    answer = " ".join("`" * size for size in range(1, 450))
    ticks = [time.monotonic()]

    async def tick() -> None:
        while True:
            ticks.append(time.monotonic())
            await asyncio.sleep(0.005)

    ticking = asyncio.create_task(tick())
    gc.disable()
    try:
        assert len(await asyncio.to_thread(claims, answer)) == 1
    finally:
        gc.enable()
    ticks.append(time.monotonic())
    ticking.cancel()

    assert max(later - earlier for earlier, later in pairwise(ticks)) < 0.1


def test_a_claim_holds_its_result_citations_and_the_numbers_it_types():
    answer = (
        "1. Accuracy was [run_12:accuracy] over 1,200 trials, not `0.5` or "
        "https://example.org/0.7.\n```\nscore = 0.8\n```\nOdd [run_x] and -3e-4."
    )

    found = claims(answer)

    assert [
        (
            [result.written for result in claim.results],
            [(result.run, result.metric, result.alone) for result in claim.results],
            claim.numbers,
            claim.stray_ids,
        )
        for claim in found
    ] == [
        (["[run_12:accuracy]"], [(12, "accuracy", True)], ("1,200",), ()),
        ([], [], (), ()),
        ([], [], ("-3e-4",), ("[run_x]",)),
    ]


@pytest.mark.parametrize(
    ("answer", "alone"),
    [
        ("Accuracy was [run_1:accuracy].", True),
        ("Accuracy was [run_1:accuracy]", True),
        ("Was it [run_1:accuracy]? Yes.", True),
        ("Accuracy was [run_1:accuracy] on the test set.", True),
        ("Accuracy was [run_1:accuracy]\tthen fell.", True),
        ("Accuracy was [run_1:accuracy]\r\nThen it fell.", True),
        ("\u00d6l\u00e7\u00fcm [run_1:accuracy].", True),
        ("\u01c5 [run_1:accuracy]", True),
        ("| accuracy | [run_1:accuracy] |", True),
        ("| accuracy |  [run_1:accuracy]\t|", True),
        ("Loss fell to -**[run_1:accuracy]**", False),
        ("Gain 5*[run_1:accuracy]*", False),
        ("-([run_1:accuracy])", False),
        ("Acc=-=[run_1:accuracy]", False),
        ("1|[run_1:accuracy]", False),
        ("\u30fc [run_1:accuracy]", False),
        ("\u4e00 [run_1:accuracy]", False),
        ("Accuracy e\u0301 [run_1:accuracy].", False),
        ("Accuracy was 5 [run_1:accuracy].", False),
        ("Accuracy was  [run_1:accuracy].", False),
        ("Accuracy was\t[run_1:accuracy].", False),
        ("Accuracy was\u00a0[run_1:accuracy].", False),
        ("Accuracy was[run_1:accuracy].", False),
        ("Accuracy: [run_1:accuracy].", False),
        ("Accuracy ([run_1:accuracy]) held.", False),
        ("[run_1:accuracy] was the accuracy.", False),
        ("- [run_1:accuracy]", False),
        ("Accuracy was [run_1:accuracy]!1", False),
        ("Accuracy was [run_1:accuracy]%.", False),
        ("Accuracy was [run_1:accuracy]\x1f%", False),
        ("Accuracy was [run_1:accuracy].\x85%", False),
        ("Accuracy was [run_1:accuracy]\u00a0%", False),
        ("Accuracy was [run_1:accuracy]\u2028%", False),
        ("Accuracy was [run_1:accuracy]\u3000%", False),
        ("Accuracy was [run_1:accuracy].5 higher.", False),
        ("Accuracy was [run_1:accuracy]) held.", False),
        ("Accuracy was [run_1:accuracy]* held.", False),
        ("Accuracy was [run_1:accuracy]: held.", False),
        ("| accuracy | -[run_1:accuracy] |", False),
        ("| accuracy | [run_1:accuracy] % |", False),
        ("|[run_1:accuracy]|", False),
        ("| accuracy | -\\| [run_1:accuracy] |", False),
        ("| accuracy | -\\\\| [run_1:accuracy] |", False),
        ("Accuracy rose [src_7f3a9c2e81b4:2] [run_1:accuracy].", False),
    ],
)
def test_a_result_citation_stands_alone_only_after_a_cased_letter_and_a_space_or_as_a_table_cell(
    answer: str, alone: bool
):
    found = [result.alone for claim in claims(answer) for result in claim.results]

    assert found == [alone]


@pytest.mark.parametrize(
    ("answer", "plain"),
    [
        ("Accuracy was [run_1:accuracy].", True),
        ("- Accuracy was [run_1:accuracy].", True),
        ("> Accuracy was [run_1:accuracy].", True),
        ("| a | b |\n| - | - |\n| accuracy | [run_1:accuracy] |", True),
        ("**Note.** Accuracy was [run_1:accuracy].", True),
        ("Accuracy was [run_1:accuracy] in `~/x` with `$HOME`.", True),
        ("Accuracy was [run_1:accuracy] when a < b.", True),
        ("~~Accuracy was [run_1:accuracy] then.~~", False),
        ("~Accuracy was [run_1:accuracy] then.~", False),
        ("~~First. Accuracy was [run_1:accuracy] then. Last.~~", False),
        ("Note <!-- Accuracy was [run_1:accuracy] --> here.", False),
        ("<!--\nAccuracy was [run_1:accuracy] here.\n-->", False),
        ("<span hidden>\n\nAccuracy was [run_1:accuracy].\n\n</span>", False),
        ("$-\\phantom x [run_1:accuracy] $", False),
        ("Accuracy was [run_1:accuracy].\n\nIt cost $5.", False),
        ("![Accuracy was [run_1:accuracy] here](chart.png)", False),
        ("[Accuracy was [run_1:accuracy] here](https://example.org)", False),
        ('[a](https://example.org "Accuracy was [run_1:accuracy] here")', False),
        ('[a]: https://example.org "Accuracy was [run_1:accuracy] here"\n\n[a]', False),
        ("*Accuracy was [run_1:accuracy] then.*", False),
        ("# Accuracy was [run_1:accuracy]", False),
        ("Accuracy was [run_1:accuracy]\n---", False),
        ("    Accuracy was [run_1:accuracy].", False),
        ("Accuracy\ue000 was [run_1:accuracy].", False),
        ("![$](a) Accuracy was [run_1:accuracy]. ![$](b)", False),
        ("![<b>](a) Accuracy was [run_1:accuracy].", False),
    ],
)
def test_a_result_citation_s_value_must_show_as_plain_text_of_a_paragraph_or_cell(
    answer: str, plain: bool
):
    found = [
        (result.alone, result.plain)
        for claim in claims(answer)
        for result in claim.results
    ]

    assert found == [(True, plain)]
    assert bool(result_values(answer, {1: {"accuracy": "0.9"}})) == plain


def test_only_a_result_citation_standing_alone_gets_its_value():
    answer = (
        "It was [run_12:accuracy], -[run_12:accuracy], not `[run_12:accuracy]` "
        "or [run_3:accuracy].\n| accuracy | [run_12:accuracy] |"
    )

    assert result_values(answer, {12: {"accuracy": "0.9"}}) == [
        (answer.index("[run_12"), "\u20660.9\u2069"),
        (answer.rindex("[run_12"), "\u20660.9\u2069"),
    ]


def test_a_claim_holds_every_bidirectional_control_written_in_or_before_it():
    answer = (
        "\u202eAccuracy was high. It fell `\u2066x`.\n```\n&#X202e;\n```\n"
        "&rlm;Then &#0008207; &#12345678; &#x2066 &#x202f; \u061cheld."
    )

    assert [(claim.text, claim.direction_controls) for claim in claims(answer)] == [
        ("\u202eAccuracy was high.", ("U+202E",)),
        ("It fell `\u2066x`.", ("U+2066",)),
        ("```\n&#X202e;\n```", ("&#X202e;",)),
        (
            "&rlm;Then &#0008207; &#12345678; &#x2066 &#x202f; \u061cheld.",
            ("&rlm;", "&#0008207;", "U+061C"),
        ),
    ]


def test_a_number_is_signed_or_not_with_or_without_digits_before_its_point():
    answer = (
        "It was .876543 or +3 or \u22122 or -0.5, in 0.90-0.95, near 0.93 (95% CI)."
    )

    (claim,) = claims(answer)

    assert claim.numbers == (
        ".876543",
        "+3",
        "\u22122",
        "-0.5",
        "0.90",
        "0.95",
        "0.93",
        "95",
    )


def test_a_number_after_a_letter_and_a_hyphen_or_in_a_date_is_not_a_number():
    answer = "GPT-4 and Llama-3.1 shipped on 2026-12-01, with 4 runs of 3-4 steps."

    (claim,) = claims(answer)

    assert claim.numbers == ("4", "3", "4")
