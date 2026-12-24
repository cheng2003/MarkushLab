"""Compatibility alias for markush.substituents.matching.cut_preferences."""
import sys

from markush.substituents.matching import cut_preferences as _implementation

sys.modules[__name__] = _implementation
