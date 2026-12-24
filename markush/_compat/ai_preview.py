"""Compatibility alias for markush.agents.ai_preview."""
import sys

from markush.agents import ai_preview as _implementation

sys.modules[__name__] = _implementation
