"""Compatibility alias for markush.substituents.review.assignment_trace."""
import sys

from markush.substituents.review import assignment_trace as _implementation

sys.modules[__name__] = _implementation
