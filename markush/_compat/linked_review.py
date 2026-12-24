"""Compatibility alias for markush.substituents.matching.linked_review."""
import sys

from markush.substituents.matching import linked_review as _implementation

sys.modules[__name__] = _implementation
