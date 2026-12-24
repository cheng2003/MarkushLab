"""Compatibility alias for markush.substituents.fragments.quality."""
import sys

from markush.substituents.fragments import quality as _implementation

sys.modules[__name__] = _implementation
