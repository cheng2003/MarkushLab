"""Compatibility alias for markush.revisions.lineage."""
import sys

from markush.revisions import lineage as _implementation

sys.modules[__name__] = _implementation
