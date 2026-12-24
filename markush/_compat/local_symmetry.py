"""Compatibility alias for markush.substituents.matching.local_symmetry."""
import sys

from markush.substituents.matching import local_symmetry as _implementation

sys.modules[__name__] = _implementation
