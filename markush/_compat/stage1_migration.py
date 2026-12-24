"""Compatibility alias for markush.revisions.constraint_transfer."""
import sys

from markush.revisions import constraint_transfer as _implementation

sys.modules[__name__] = _implementation
