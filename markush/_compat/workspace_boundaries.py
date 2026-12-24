"""Compatibility alias for markush.formulas.designs.boundaries."""
import sys

from markush.formulas.designs import boundaries as _implementation

sys.modules[__name__] = _implementation
