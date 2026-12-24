"""Compatibility alias for markush.formulas.designs.chain."""
import sys

from markush.formulas.designs import chain as _implementation

sys.modules[__name__] = _implementation
