"""Compatibility alias for markush.revisions.queries."""
import sys

from markush.revisions import queries as _implementation

sys.modules[__name__] = _implementation
