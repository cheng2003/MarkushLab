"""Compatibility alias for markush.revisions.commit."""
import sys

from markush.revisions import commit as _implementation

sys.modules[__name__] = _implementation
