"""Compatibility alias for markush.formulas.names."""
import sys

from markush.formulas import names as _implementation

sys.modules[__name__] = _implementation
