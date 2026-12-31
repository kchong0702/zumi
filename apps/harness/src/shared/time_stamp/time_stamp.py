from datetime import UTC, datetime, tzinfo
from zoneinfo import ZoneInfo


def time_stamp(at: datetime, timezone: str | None) -> str:
    """at where the user is, such as [Wed 31 Dec 2026, 11:20 Asia/Kuala_Lumpur], in UTC
    when timezone isn't known"""
    try:
        zone: tzinfo = UTC if timezone is None else ZoneInfo(timezone)
    except (OSError, ValueError, KeyError):
        zone = UTC
    return f"[{at.astimezone(zone):%a %d %b %Y, %H:%M} {zone}]"
