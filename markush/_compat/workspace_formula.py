"""Compatibility alias for markush.formulas.designs.intake."""
import sys

from markush.formulas.designs import intake as _implementation

sys.modules[__name__] = _implementation
