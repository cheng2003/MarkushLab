"""Compatibility alias for markush.substituents.matching.port_search."""
import sys

from markush.substituents.matching import port_search as _implementation

sys.modules[__name__] = _implementation
