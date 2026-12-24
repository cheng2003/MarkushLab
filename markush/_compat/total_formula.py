"""Compatibility alias for markush.formulas.total_formula."""
import sys

from markush.formulas import total_formula as _implementation

sys.modules[__name__] = _implementation
