"""Stable entry point for the system draft and legacy claim helpers."""
import sys

from .exports import drafts as _implementation

# Share claim assembly and its runtime overrides with the package entry point.
sys.modules[__name__] = _implementation
