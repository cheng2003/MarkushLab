"""Compatibility alias for markush.agents.chain_session."""
import sys

from markush.agents import chain_session as _implementation

sys.modules[__name__] = _implementation
