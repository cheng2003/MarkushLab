"""Compatibility alias for markush.api.formula_merge."""
import sys

from markush.api import formula_merge as _implementation

sys.modules[__name__] = _implementation
