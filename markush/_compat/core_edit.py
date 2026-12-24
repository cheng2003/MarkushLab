"""Compatibility alias for markush.formulas.core_edit."""
import sys

from markush.formulas import core_edit as _implementation

sys.modules[__name__] = _implementation
