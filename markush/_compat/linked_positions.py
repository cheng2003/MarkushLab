"""Compatibility alias for markush.substituents.matching.linked_positions."""
import sys

from markush.substituents.matching import linked_positions as _implementation

sys.modules[__name__] = _implementation
