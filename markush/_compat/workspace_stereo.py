"""Compatibility alias for markush.substituents.review.stereo."""
import sys

from markush.substituents.review import stereo as _implementation

sys.modules[__name__] = _implementation
