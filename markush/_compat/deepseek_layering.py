"""Compatibility alias for markush.agents.providers.deepseek_layering."""
import sys

from markush.agents.providers import deepseek_layering as _implementation

sys.modules[__name__] = _implementation
