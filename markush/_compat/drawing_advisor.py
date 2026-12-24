"""Compatibility alias for markush.agents.drawing_advisor."""
import sys

from markush.agents import drawing_advisor as _implementation

sys.modules[__name__] = _implementation
