"""Compatibility alias for markush.agents.layout_sampling."""
import sys

from markush.agents import layout_sampling as _implementation

sys.modules[__name__] = _implementation
