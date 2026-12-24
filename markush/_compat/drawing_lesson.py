"""Compatibility alias for markush.substituents.drawing.lesson."""
import sys

from markush.substituents.drawing import lesson as _implementation

sys.modules[__name__] = _implementation
