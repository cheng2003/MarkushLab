"""Compatibility alias for markush.agents.design_advice."""
import sys

from markush.agents import design_advice as _implementation

sys.modules[__name__] = _implementation
