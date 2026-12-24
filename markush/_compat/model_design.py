"""Compatibility alias for markush.agents.model_design."""
import sys

from markush.agents import model_design as _implementation

sys.modules[__name__] = _implementation
