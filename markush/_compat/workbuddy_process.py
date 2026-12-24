"""Compatibility alias for markush.agents.providers.workbuddy_process."""
import sys

from markush.agents.providers import workbuddy_process as _implementation

sys.modules[__name__] = _implementation
