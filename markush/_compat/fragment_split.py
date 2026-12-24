"""Compatibility alias for markush.substituents.fragments.split."""
import sys

from markush.substituents.fragments import split as _implementation

sys.modules[__name__] = _implementation
