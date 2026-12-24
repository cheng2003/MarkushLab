"""Compatibility alias for markush.substituents.drawing.batch."""
import sys

from markush.substituents.drawing import batch as _implementation

sys.modules[__name__] = _implementation
