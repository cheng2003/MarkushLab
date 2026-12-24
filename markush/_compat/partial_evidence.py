"""Compatibility alias for markush.substituents.review.partial_evidence."""
import sys

from markush.substituents.review import partial_evidence as _implementation

sys.modules[__name__] = _implementation
