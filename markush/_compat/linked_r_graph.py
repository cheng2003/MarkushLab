"""Compatibility alias for markush.substituents.matching.linked_graph."""
import sys

from markush.substituents.matching import linked_graph as _implementation

sys.modules[__name__] = _implementation
