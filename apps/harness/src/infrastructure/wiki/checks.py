from collections.abc import Callable, Sequence
from pathlib import Path

PageCheck = Callable[[Path, str], Sequence[str]]
"""Checks one page, given the wiki's root and the page's path from it, and returns why
it fails, nothing when it passes"""

PAGE_CHECKS: tuple[PageCheck, ...] = ()
"""The checks every page a run changed must pass before its edits land"""
