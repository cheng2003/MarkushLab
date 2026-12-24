"""Compatibility alias for markush.substituents.drawing.rules."""
import sys

from markush.substituents.drawing import rules as _implementation

sys.modules[__name__] = _implementation
