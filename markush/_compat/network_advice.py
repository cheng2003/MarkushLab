"""Compatibility alias for markush.agents.network_advice."""
import sys

from markush.agents import network_advice as _implementation

sys.modules[__name__] = _implementation
