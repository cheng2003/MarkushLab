"""Compatibility alias for markush.substituents.review.handlers."""
import sys

from markush.substituents.review import handlers as _implementation

sys.modules[__name__] = _implementation
