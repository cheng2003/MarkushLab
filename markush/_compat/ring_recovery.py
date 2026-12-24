"""Compatibility alias for markush.formulas.ring_recovery."""
import sys

from markush.formulas import ring_recovery as _implementation

sys.modules[__name__] = _implementation
