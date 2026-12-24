"""Compatibility alias for markush.chem.candidates."""
import sys

from markush.chem import candidates as _implementation

sys.modules[__name__] = _implementation
