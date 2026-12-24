"""Compatibility alias for markush.formulas.designs.refinement."""
import sys

from markush.formulas.designs import refinement as _implementation

sys.modules[__name__] = _implementation
