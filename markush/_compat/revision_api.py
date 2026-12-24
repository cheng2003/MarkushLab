"""Compatibility alias for markush.api.revisions."""
import sys

from markush.api import revisions as _implementation

sys.modules[__name__] = _implementation
