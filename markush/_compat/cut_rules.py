"""Compatibility alias for markush.substituents.matching.cut_rules."""
import sys

from markush.substituents.matching import cut_rules as _implementation

sys.modules[__name__] = _implementation
