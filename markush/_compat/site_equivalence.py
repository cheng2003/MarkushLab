"""Compatibility alias for markush.substituents.matching.site_equivalence."""
import sys

from markush.substituents.matching import site_equivalence as _implementation

sys.modules[__name__] = _implementation
