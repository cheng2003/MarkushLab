"""Compatibility alias for markush.substituents.drawing.diagnostics."""
import sys

from markush.substituents.drawing import diagnostics as _implementation

sys.modules[__name__] = _implementation
