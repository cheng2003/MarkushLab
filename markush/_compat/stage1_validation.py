"""Compatibility alias for markush.revisions.validation."""
import sys

from markush.revisions import validation as _implementation

sys.modules[__name__] = _implementation
