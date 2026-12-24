"""Compatibility alias for markush.substituents.review.fragments."""
import sys

from markush.substituents.review import fragments as _implementation

sys.modules[__name__] = _implementation
