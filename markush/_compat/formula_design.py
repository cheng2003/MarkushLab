"""Compatibility alias for markush.formulas.design."""
import sys

from markush.formulas import design as _implementation

sys.modules[__name__] = _implementation
