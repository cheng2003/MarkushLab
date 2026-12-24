"""Compatibility alias for markush.api.formulas.schemes."""
import sys

from markush.api.formulas import schemes as _implementation

sys.modules[__name__] = _implementation
