"""Compatibility alias for markush.substituents.fragments.index."""
import sys

from markush.substituents.fragments import index as _implementation

sys.modules[__name__] = _implementation
