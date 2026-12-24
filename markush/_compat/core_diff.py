"""Compatibility alias for markush.formulas.core_diff."""
import sys

from markush.formulas import core_diff as _implementation

sys.modules[__name__] = _implementation
