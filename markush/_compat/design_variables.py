"""Compatibility alias for markush.formulas.design_variables."""
import sys

from markush.formulas import design_variables as _implementation

sys.modules[__name__] = _implementation
