"""Compatibility alias for markush.agents.chain_advisor."""
import sys

from markush.agents import chain_advisor as _implementation

sys.modules[__name__] = _implementation
