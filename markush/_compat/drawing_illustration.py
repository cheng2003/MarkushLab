"""Compatibility alias for markush.substituents.drawing.illustration."""
import sys

from markush.substituents.drawing import illustration as _implementation

sys.modules[__name__] = _implementation
