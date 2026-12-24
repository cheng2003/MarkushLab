"""Compatibility alias for markush.api.projects."""
import sys

from markush.api import projects as _implementation

sys.modules[__name__] = _implementation
