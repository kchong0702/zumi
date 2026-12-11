import asyncio
import gc
import time
from itertools import pairwise

from src.infrastructure.sources import claims, with_results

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
        "1. Accuracy was 0.9 [run_12:accuracy] over 1,200 trials, not `0.5` or "
        "https://example.org/0.7.\n```\nscore = 0.8\n```\nOdd [run_x] and -3e-4."
    )

    found = claims(answer)

    assert [
        (
            [result.written for result in claim.results],
            [(result.run, result.metric, result.typed) for result in claim.results],
            claim.numbers,
            claim.stray_ids,
        )
        for claim in found
    ] == [
        (["[run_12:accuracy]"], [(12, "accuracy", "0.9")], ("1,200",), ()),
        ([], [], (), ()),
        ([], [], ("-3e-4",), ("[run_x]",)),
    ]


def test_a_cited_result_gets_its_value_written_once_and_loses_it_again():
    values = {12: {"accuracy": "0.9"}}
    answer = (
        "It was [run_12:accuracy], 10.9 [run_12:accuracy], not `[run_12:accuracy]` "
        "or [run_3:accuracy]."
    )

    shown = with_results(answer, values, shown=True)

    assert shown == (
        "It was 0.9 [run_12:accuracy], 10.9 0.9 [run_12:accuracy], not "
        "`[run_12:accuracy]` or [run_3:accuracy]."
    )
    assert with_results(shown, values, shown=True) == shown
    assert with_results(shown, values, shown=False) == answer


def test_a_number_is_signed_or_not_with_or_without_digits_before_its_point():
    answer = (
        "It was .876543 or +3 or \u22122 or -0.5, in 0.90-0.95, near .95 "
        "[run_1:accuracy], \u22120.95 [run_1:accuracy], +0.95 % [run_1:accuracy], "
        "0.94, [run_1:accuracy] and 0.93 (95% CI) [run_1:accuracy]."
    )

    (claim,) = claims(answer)

    assert claim.numbers == (
        ".876543",
        "+3",
        "\u22122",
        "-0.5",
        "0.90",
        "0.95",
        "0.94",
        "0.93",
        "95",
    )
    assert [result.typed for result in claim.results] == [
        ".95",
        "\u22120.95",
        "+0.95",
        None,
        None,
    ]


def test_a_value_after_a_sign_is_not_taken_as_the_value_its_citation_shows():
    answer = "It was \u22120.95 [run_1:accuracy] or +0.95 [run_1:accuracy]."

    assert with_results(answer, {1: {"accuracy": "0.95"}}, shown=False) == answer
