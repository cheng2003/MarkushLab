"""Compatibility alias for markush.infrastructure.backup."""
import sys

from markush.infrastructure import backup as _implementation

sys.modules[__name__] = _implementation
