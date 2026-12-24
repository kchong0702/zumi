from pathlib import Path

import pytest
from pydantic import ValidationError

from x0_guardrail import Policy


def test_a_policy_loads_from_yaml(tmp_path: Path):
    path = tmp_path / "policy.yaml"
    path.write_text("about: A mail assistant.\nalways_ask: [delete]\n")

    assert Policy.load(path) == Policy(
        about="A mail assistant.", always_ask=frozenset({"delete"})
    )


def test_a_misspelled_rule_is_refused(tmp_path: Path):
    path = tmp_path / "policy.yaml"
    path.write_text("about: A mail assistant.\nallways_ask: [delete]\n")

    with pytest.raises(ValidationError):
        Policy.load(path)
