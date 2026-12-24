"""Compatibility alias for markush.substituents.review.cut_preview."""
import sys

from markush.substituents.review import cut_preview as _implementation

sys.modules[__name__] = _implementation
