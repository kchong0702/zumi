from src.shared.outbox.enums import Subject

QUEUE_SUBJECTS = (Subject.runs_started, Subject.citations_refresh)
"""The subjects sent to other services through the message queue"""
