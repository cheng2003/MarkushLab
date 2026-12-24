"""Compatibility alias for markush.substituents.drawing.scratch."""
import sys

from markush.substituents.drawing import scratch as _implementation

sys.modules[__name__] = _implementation
