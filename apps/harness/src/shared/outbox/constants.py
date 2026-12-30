from datetime import timedelta

from sqlalchemy import func

from src.shared.outbox.enums import Subject

QUEUE_SUBJECTS = (Subject.runs_started, Subject.citations_refresh)
"""The subjects sent to other services through the message queue"""

NEXT_MIDNIGHT = func.date_trunc("day", func.now(), "UTC") + timedelta(days=1)
"""The next midnight UTC"""
