"""Compatibility alias for markush.chem.links."""
import sys

from markush.chem import links as _implementation

sys.modules[__name__] = _implementation
