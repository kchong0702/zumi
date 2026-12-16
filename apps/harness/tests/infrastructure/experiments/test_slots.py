from uuid import uuid4

import pytest

from src.core.config import ExperimentSettings
from src.infrastructure.experiments import ExperimentSlots, ExperimentUnrunnable


def test_a_users_research_calls_and_editor_runs_share_the_users_cap():
    slots = ExperimentSlots(
        ExperimentSettings(max_running_per_user=2, max_running_per_call=3)
    )
    user = uuid4()

    with slots.held(user, "call-a"), slots.held(user, None):
        with pytest.raises(ExperimentUnrunnable), slots.held(user, "call-b"):
            pass
        with slots.held(uuid4(), "call-b"):
            pass
    with slots.held(user, "call-b"), slots.held(user, None):
        pass
