"""Compatibility alias for markush.chem.rebuild."""
import sys

from markush.chem import rebuild as _implementation

sys.modules[__name__] = _implementation
