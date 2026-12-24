"""Compatibility alias for markush.revisions.mutations."""
import sys

from markush.revisions import mutations as _implementation

sys.modules[__name__] = _implementation
