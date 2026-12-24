"""Compatibility alias for markush.agents.drawing_assist."""
import sys

from markush.agents import drawing_assist as _implementation

sys.modules[__name__] = _implementation
