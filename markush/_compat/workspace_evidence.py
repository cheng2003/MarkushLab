"""Compatibility alias for markush.substituents.review.deferred."""
import sys

from markush.substituents.review import deferred as _implementation

sys.modules[__name__] = _implementation
