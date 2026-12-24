"""Compatibility alias for markush.agents.providers.managed_agents."""
import sys

from markush.agents.providers import managed_agents as _implementation

sys.modules[__name__] = _implementation
