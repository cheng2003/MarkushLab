"""Compatibility alias for markush.agents.providers.workbuddy_sdk."""
import sys

from markush.agents.providers import workbuddy_sdk as _implementation

sys.modules[__name__] = _implementation
