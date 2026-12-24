"""Compatibility alias for markush.substituents.review.proof."""
import sys

from markush.substituents.review import proof as _implementation

sys.modules[__name__] = _implementation
