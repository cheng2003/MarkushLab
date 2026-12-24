"""Compatibility alias for markush.projects.feedback."""
import sys

from markush.projects import feedback as _implementation

sys.modules[__name__] = _implementation
