"""Compatibility alias for markush.substituents.fragments.tree."""
import sys

from markush.substituents.fragments import tree as _implementation

sys.modules[__name__] = _implementation
