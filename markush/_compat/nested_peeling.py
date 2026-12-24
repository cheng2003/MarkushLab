"""Compatibility alias for markush.substituents.fragments.nested_peeling."""
import sys

from markush.substituents.fragments import nested_peeling as _implementation

sys.modules[__name__] = _implementation
