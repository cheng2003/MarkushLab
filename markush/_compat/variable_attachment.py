"""Compatibility alias for markush.formulas.variable_attachment."""
import sys

from markush.formulas import variable_attachment as _implementation

sys.modules[__name__] = _implementation
