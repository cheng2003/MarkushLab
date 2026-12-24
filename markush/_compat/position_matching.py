"""Compatibility alias for markush.substituents.matching.position_matching."""
import sys

from markush.substituents.matching import position_matching as _implementation

sys.modules[__name__] = _implementation
