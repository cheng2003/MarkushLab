"""Compatibility alias for markush.chem.coverage."""
import sys

from markush.chem import coverage as _implementation

sys.modules[__name__] = _implementation
