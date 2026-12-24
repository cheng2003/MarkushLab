"""Compatibility alias for markush.api.design_comparison."""
import sys

from markush.api import design_comparison as _implementation

sys.modules[__name__] = _implementation
