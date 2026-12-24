"""Compatibility alias for markush.chem.input_chirality."""
import sys

from markush.chem import input_chirality as _implementation

sys.modules[__name__] = _implementation
