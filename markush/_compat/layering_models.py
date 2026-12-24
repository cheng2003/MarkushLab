"""Compatibility alias for markush.agents.providers.layering_models."""
import sys

from markush.agents.providers import layering_models as _implementation

sys.modules[__name__] = _implementation
