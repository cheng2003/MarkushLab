"""Compatibility alias for markush.substituents.matching.site_mapping."""
import sys

from markush.substituents.matching import site_mapping as _implementation

sys.modules[__name__] = _implementation
