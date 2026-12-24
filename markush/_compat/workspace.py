"""Compatibility alias for markush.projects.navigation."""
import sys

from markush.projects import navigation as _implementation

sys.modules[__name__] = _implementation
