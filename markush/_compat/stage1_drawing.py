"""Compatibility alias for markush.substituents.drawing.catalog."""
import sys

from markush.substituents.drawing import catalog as _implementation

sys.modules[__name__] = _implementation
