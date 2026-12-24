"""Compatibility alias for markush.substituents.review.joint_values."""
import sys

from markush.substituents.review import joint_values as _implementation

sys.modules[__name__] = _implementation
