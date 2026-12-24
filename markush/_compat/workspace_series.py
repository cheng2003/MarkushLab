"""Compatibility alias for markush.formulas.designs.series."""
import sys

from markush.formulas.designs import series as _implementation

sys.modules[__name__] = _implementation
