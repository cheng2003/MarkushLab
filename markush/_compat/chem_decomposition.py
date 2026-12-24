"""Compatibility alias for markush.chem.decomposition."""
import sys

from markush.chem import decomposition as _implementation

sys.modules[__name__] = _implementation
