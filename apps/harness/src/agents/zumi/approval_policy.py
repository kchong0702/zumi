from pathlib import Path

from x0_guardrail import Policy

POLICY = Policy.load(Path(__file__).with_suffix(".yaml"))
"""When Zumi asks the user before it changes something"""
