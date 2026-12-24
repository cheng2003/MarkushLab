"""Compatibility alias for markush.formulas.designs.proposals."""
import sys

from markush.formulas.designs import proposals as _implementation

sys.modules[__name__] = _implementation
