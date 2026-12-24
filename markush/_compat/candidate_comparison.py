"""Compatibility alias for markush.agents.candidate_comparison."""
import sys

from markush.agents import candidate_comparison as _implementation

sys.modules[__name__] = _implementation
