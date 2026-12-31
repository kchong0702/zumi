from datetime import UTC, datetime

import pytest

from src.shared.time_stamp import time_stamp

AT = datetime(2026, 12, 31, 3, 20, tzinfo=UTC)


@pytest.mark.parametrize(
    ("timezone", "stamp"),
    [
        ("Asia/Kuala_Lumpur", "[Thu 31 Dec 2026, 11:20 Asia/Kuala_Lumpur]"),
        ("America/New_York", "[Wed 30 Dec 2026, 22:20 America/New_York]"),
        ("Mars/Base", "[Thu 31 Dec 2026, 03:20 UTC]"),
        (None, "[Thu 31 Dec 2026, 03:20 UTC]"),
    ],
)
def test_a_time_is_stamped_where_the_user_is_or_in_utc(
    timezone: str | None, stamp: str
):
    assert time_stamp(AT, timezone) == stamp
