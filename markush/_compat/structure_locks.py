"""Compatibility alias for markush.revisions.structure_locks."""
import sys

from markush.revisions import structure_locks as _implementation

sys.modules[__name__] = _implementation
