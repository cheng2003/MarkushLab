"""Compatibility alias for markush.agents.model_policy."""
import sys

from markush.agents import model_policy as _implementation

sys.modules[__name__] = _implementation
