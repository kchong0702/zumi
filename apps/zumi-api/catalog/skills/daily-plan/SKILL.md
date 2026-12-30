---
name: daily-plan
description: Plan the user's day around their calendar. Read this when the user asks what their day looks like, asks you to plan today or another day, or asks what to do first.
metadata:
  author: "kchong0702"
  version: "1.0"
---

# Daily plan

1. Work out which day the user means from their current time and timezone. Without a day in their message, plan today.
2. List that day's calendar events with your calendar tool. Read every calendar the user keeps, not only the main one.
   - When you have no calendar tool, say first that you can't use their calendar right now and that the Skills & MCP page shows whether it needs connecting or reconnecting. Then plan only from what the user told you, and don't guess any event.
   - When the calendar tool fails, say so and plan from what the user told you.
3. Collect the tasks the user named in this chat for that day. Add none of your own.
4. Put the events and tasks in one order for the day:
   - Events stay at their own time. Leave out the ones the user declined.
   - Put tasks in the gaps between events, the one with the nearest deadline first. When no deadline is known, put the task that needs the longest quiet time in the longest gap.
   - When two events overlap, say so and ask which one they will go to.
   - When the tasks don't fit, say which ones are left over.

Answer with one line on how full the day is, then the list, one line for each entry: the time, what it is and, for an event, where it is or how to join when the calendar says so. Give times in the user's timezone. For today, leave out what is already over.

The plan is only text in the chat. Don't say that you added, moved or declined anything in the calendar.
