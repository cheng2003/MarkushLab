"""Compatibility alias for markush.revisions.changes."""
import sys

from markush.revisions import changes as _implementation

sys.modules[__name__] = _implementation
