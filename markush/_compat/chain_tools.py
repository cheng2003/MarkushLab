"""Compatibility alias for markush.agents.chain_tools."""
import sys

from markush.agents import chain_tools as _implementation

sys.modules[__name__] = _implementation
