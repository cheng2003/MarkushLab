"""Compatibility alias for markush.api.formulas.drawing."""
import sys

from markush.api.formulas import drawing as _implementation

sys.modules[__name__] = _implementation
