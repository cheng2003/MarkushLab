"""Compatibility alias for markush.formulas.designs.runs."""
import sys

from markush.formulas.designs import runs as _implementation

sys.modules[__name__] = _implementation
