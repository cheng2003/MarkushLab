"""Compatibility alias for markush.chem.refinement."""
import sys

from markush.chem import refinement as _implementation

sys.modules[__name__] = _implementation
