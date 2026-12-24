"""Compatibility alias for markush.api.formulas.selection."""
import sys

from markush.api.formulas import selection as _implementation

sys.modules[__name__] = _implementation
