"""Compatibility alias for markush.substituents.matching.candidates."""
import sys

from markush.substituents.matching import candidates as _implementation

sys.modules[__name__] = _implementation
