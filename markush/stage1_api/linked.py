"""Compatibility alias for markush.api.formulas.linked."""
import sys

from markush.api.formulas import linked as _implementation

sys.modules[__name__] = _implementation
