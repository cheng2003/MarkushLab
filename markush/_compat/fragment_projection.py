"""Compatibility alias for markush.substituents.fragments.projection."""
import sys

from markush.substituents.fragments import projection as _implementation

sys.modules[__name__] = _implementation
