"""Compatibility alias for markush.substituents.matching.linked_solver."""
import sys

from markush.substituents.matching import linked_solver as _implementation

sys.modules[__name__] = _implementation
