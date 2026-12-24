"""Compatibility alias for markush.revisions.decisions."""
import sys

from markush.revisions import decisions as _implementation

sys.modules[__name__] = _implementation
