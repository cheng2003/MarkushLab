"""Compatibility alias for markush.substituents.drawing.alternatives."""
import sys

from markush.substituents.drawing import alternatives as _implementation

sys.modules[__name__] = _implementation
