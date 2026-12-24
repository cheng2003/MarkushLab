"""Compatibility alias for markush.projects.access."""
import sys

from markush.projects import access as _implementation

sys.modules[__name__] = _implementation
