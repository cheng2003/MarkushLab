"""Compatibility alias for markush.formulas.display."""
import sys

from markush.formulas import display as _implementation

sys.modules[__name__] = _implementation
