from uuid import uuid4

import pytest

from src.core.config import ExperimentSettings
from src.infrastructure.experiments import ExperimentSlots, ExperimentUnrunnable


def test_a_users_runs_and_editor_runs_share_the_users_cap():
    slots = ExperimentSlots(
        ExperimentSettings(max_running_per_user=2, max_running_per_run=3)
    )
    user = uuid4()
    run_a, run_b = uuid4(), uuid4()

    with slots.held(user, run_a), slots.held(user, None):
        with pytest.raises(ExperimentUnrunnable), slots.held(user, run_b):
            pass
        with slots.held(uuid4(), run_b):
            pass
    with slots.held(user, run_b), slots.held(user, None):
        pass
