from pydantic import BaseModel, ConfigDict, JsonValue


class Action(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    minor: bool = False
    """Whether it is easily undone and reaches nobody else, so it runs without asking
    unless the user wants every action asked"""

    major_with: frozenset[str] = frozenset()
    """What makes a minor action one to ask about, when its arguments or what it acts
    on have it"""

    can_always_allow: bool = False
    """Whether the user may allow every later call too"""

    rewritable: frozenset[str] = frozenset()
    """The arguments that may differ from what the user said yes to, as long as they
    asked for the change"""

    def asks(self, args: dict[str, JsonValue], target: dict[str, JsonValue]) -> bool:
        """Whether a call with args that acts on target is one to ask the user about
        when it matters"""
        return not self.minor or any(
            args.get(name) or target.get(name) for name in self.major_with
        )


ACTIONS = {
    "create_schedule": Action(minor=True),
    "update_schedule": Action(minor=True),
    "gmail_create_draft": Action(minor=True),
    "gmail_send_message": Action(
        can_always_allow=True, rewritable=frozenset({"subject", "body"})
    ),
    "gmail_forward": Action(
        can_always_allow=True, rewritable=frozenset({"forwardText"})
    ),
    "google_calendar_create_event": Action(
        minor=True,
        major_with=frozenset({"attendees", "calendar"}),
        can_always_allow=True,
    ),
    "google_calendar_update_event": Action(
        minor=True,
        major_with=frozenset({"attendees", "addedAttendees", "calendar"}),
        can_always_allow=True,
    ),
}
"""What is known of each tool that changes something; any other asks every time"""


def action(tool: str) -> Action:
    """What is known of the tool"""
    return ACTIONS.get(tool, Action())
