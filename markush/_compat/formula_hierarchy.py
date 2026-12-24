"""Compatibility alias for markush.formulas.hierarchy."""
import sys

from markush.formulas import hierarchy as _implementation

sys.modules[__name__] = _implementation
