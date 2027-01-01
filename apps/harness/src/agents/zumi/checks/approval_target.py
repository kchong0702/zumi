import re
from collections.abc import Awaitable, Callable
from typing import Any

from fastmcp.client.client import CallToolResult
from mcp.types import TextContent
from pydantic import JsonValue
from z0_guardrail import AGENT_TRUST, Origin

from src.agents.zumi.errors import UnreadableTarget
from src.infrastructure import PRIVATE

type ReadTool = Callable[[str, dict[str, JsonValue]], Awaitable[CallToolResult]]

MAX_BODY_CHARS = 20_000
"""The most of an email's text a card shows"""


def _text(result: CallToolResult) -> str:
    """What the tool answered, as text"""
    return "\n".join(
        block.text for block in result.content if isinstance(block, TextContent)
    )


async def _data(
    read: ReadTool, tool: str, args: dict[str, JsonValue]
) -> dict[str, Any]:
    """What the account's tool answered, as the provider's own fields"""
    result = await read(tool, args)
    data = (result.structured_content or {}).get("data")
    if result.is_error:
        raise UnreadableTarget(
            AGENT_TRUST.wrap_untrusted(tool, _text(result), Origin.OUTSIDE, PRIVATE)
        )
    if not isinstance(data, dict):
        raise UnreadableTarget("The account gave no details")
    return data


async def _job(read: ReadTool, job_id: JsonValue) -> dict[str, JsonValue]:
    """The scheduled job's task and when it runs"""
    result = await read("list_schedules", {})
    job = re.search(
        rf"^id: {re.escape(str(job_id))}\ntask: (.*?)\nwhen: (.*?)$",
        _text(result),
        re.DOTALL | re.MULTILINE,
    )
    if job is None:
        raise UnreadableTarget(f"There is no job with the id {job_id}.")
    return {"task": job[1], "when": job[2]}


async def _email(
    read: ReadTool, tool: str, args: dict[str, JsonValue]
) -> dict[str, JsonValue]:
    """The addresses, text and attachments of the email or draft that tool reads;
    Google doesn't list a draft's attachments"""
    email = await _data(read, tool, args)
    body = email.get("plaintextBody") or ""
    return {
        "from": email.get("sender"),
        "to": email.get("toRecipients"),
        "cc": email.get("ccRecipients"),
        "bcc": email.get("bccRecipients"),
        "date": email.get("date"),
        "subject": email.get("subject"),
        "body": body[:MAX_BODY_CHARS],
        "shortened": len(body) > MAX_BODY_CHARS,
        "attachments": [
            attachment.get("filename") or attachment.get("mimeType")
            for attachment in email.get("attachments") or []
        ],
        "link": email.get("viewUrl"),
    }


async def _calendar(read: ReadTool, calendar_id: JsonValue) -> dict[str, JsonValue]:
    """The name of the calendar, or its id when it isn't in the user's list; none for
    their main one"""
    if calendar_id in (None, "", "primary"):
        return {}
    listed = await _data(read, "google_calendar_list_calendars", {"pageSize": 250})
    return {
        "calendar": next(
            (
                calendar.get("summary")
                for calendar in listed.get("calendars") or []
                if calendar.get("id") == calendar_id
            ),
            None,
        )
        or calendar_id
    }


async def _event(read: ReadTool, args: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """The event as it is now, its guests without the user"""
    event = await _data(
        read,
        "google_calendar_get_event",
        {key: args[key] for key in ("eventId", "calendarId") if key in args},
    )
    start, end = event.get("start") or {}, event.get("end") or {}
    return {
        "summary": event.get("summary"),
        "startTime": start.get("dateTime") or start.get("date"),
        "endTime": end.get("dateTime") or end.get("date"),
        "allDay": not start.get("dateTime"),
        "timeZone": start.get("timeZone"),
        "location": event.get("location"),
        "description": event.get("description"),
        "attendees": [
            guest.get("email")
            for guest in event.get("attendees") or []
            if not guest.get("self")
        ],
        "recurrenceData": event.get("recurrence"),
        "oneOfSeries": bool(event.get("recurringEventId")),
        "link": event.get("htmlLink"),
        **await _calendar(read, args.get("calendarId")),
    }


async def read_target(
    tool: str, args: dict[str, JsonValue], read: ReadTool
) -> dict[str, JsonValue]:
    """What the call changes, deletes or sends as it is now, named like the tool's
    arguments; empty when the arguments say it all"""
    match tool:
        case "update_schedule" | "delete_schedule":
            return await _job(read, args.get("id"))
        case "gmail_send_draft":
            return await _email(
                read, "gmail_get_draft", {"draftId": args.get("draftId")}
            )
        case "gmail_forward":
            return await _email(
                read, "gmail_get_message", {"messageId": args.get("messageId")}
            )
        case "google_calendar_create_event":
            return await _calendar(read, args.get("calendarId"))
        case "google_calendar_update_event" | "google_calendar_delete_event":
            return await _event(read, args)
        case _:
            return {}
