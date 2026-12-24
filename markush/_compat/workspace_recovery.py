"""Compatibility alias for markush.substituents.review.recovery."""
import sys

from markush.substituents.review import recovery as _implementation

sys.modules[__name__] = _implementation
