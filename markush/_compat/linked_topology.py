"""Compatibility alias for markush.substituents.matching.linked_topology."""
import sys

from markush.substituents.matching import linked_topology as _implementation

sys.modules[__name__] = _implementation
