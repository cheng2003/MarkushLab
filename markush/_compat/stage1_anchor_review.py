"""Compatibility alias for markush.substituents.review.anchors."""
import sys

from markush.substituents.review import anchors as _implementation

sys.modules[__name__] = _implementation
