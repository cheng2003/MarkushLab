"""Compatibility alias for markush.substituents.matching.adjacent_rings."""
import sys

from markush.substituents.matching import adjacent_rings as _implementation

sys.modules[__name__] = _implementation
