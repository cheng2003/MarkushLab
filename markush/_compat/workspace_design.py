"""Compatibility alias for markush.formulas.designs.comparison."""
import sys

from markush.formulas.designs import comparison as _implementation

sys.modules[__name__] = _implementation
