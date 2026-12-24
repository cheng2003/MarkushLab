"""Compatibility alias for markush.substituents.fragments.choices."""
import sys

from markush.substituents.fragments import choices as _implementation

sys.modules[__name__] = _implementation
