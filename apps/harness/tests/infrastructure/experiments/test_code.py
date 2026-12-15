from pathlib import Path

import pytest

from src.infrastructure.experiments import (
    ExperimentUnrunnable,
    checked_code,
    code_sha256,
    with_note_block,
)


@pytest.mark.parametrize(
    ("files", "reason"),
    [
        ({"../x.py": ""}, "'../x.py' isn't a path inside the experiment's folder"),
        ({".env": "", "score.py": ""}, "'.env' isn't a path"),
        (
            {"score.py": "", "metrics.json": "{}"},
            "metrics.json must be written by the script",
        ),
        ({"main.py": ""}, "The script 'score.py' isn't a .py file in files"),
        ({"score.py": "x" * 11}, "The code is 11 bytes, more than 10"),
    ],
)
def test_code_that_could_escape_its_folder_or_fake_its_metrics_is_refused(
    files: dict[str, str], reason: str
):
    with pytest.raises(ExperimentUnrunnable, match=reason.replace(".", r"\.")):
        checked_code("score.py", files, 10)


def test_the_code_hash_changes_with_the_script_and_files_but_not_their_order():
    assert code_sha256("a.py", {"a.py": "1", "b.py": "2"}) == code_sha256(
        "a.py", {"b.py": "2", "a.py": "1"}
    )
    assert code_sha256("a.py", {"a.py": "1"}) != code_sha256("a.py", {"a.py": "2"})


def test_a_note_gets_the_block_once_and_loses_it_when_taken_out(tmp_path: Path):
    block = "<!-- experiment e -->\n> result\n<!-- /experiment e -->\n"
    newer = "<!-- experiment e -->\n> newer\n<!-- /experiment e -->\n"
    note = "# Pods\n\nText.\n"

    added = with_note_block(note, "e", block)
    replaced = with_note_block(added, "e", newer)

    assert added == f"# Pods\n\nText.\n\n{block}"
    assert replaced == f"# Pods\n\nText.\n\n{newer}"
    assert with_note_block(replaced, "e", None) == "# Pods\n\nText.\n\n"
    assert with_note_block(note, "other", None) == note
