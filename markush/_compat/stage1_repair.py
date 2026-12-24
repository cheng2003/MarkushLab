"""Compatibility alias for markush.substituents.matching.repair."""
import sys

from markush.substituents.matching import repair as _implementation

sys.modules[__name__] = _implementation
