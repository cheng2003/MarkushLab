"""Compatibility alias for markush.substituents.review.assignments."""
import sys

from markush.substituents.review import assignments as _implementation

sys.modules[__name__] = _implementation
