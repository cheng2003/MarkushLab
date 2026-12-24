"""Compatibility alias for markush.projects.spreadsheet."""
import sys

from markush.projects import spreadsheet as _implementation

sys.modules[__name__] = _implementation
