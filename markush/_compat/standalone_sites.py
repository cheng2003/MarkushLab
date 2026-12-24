"""Compatibility alias for markush.substituents.matching.standalone_sites."""
import sys

from markush.substituents.matching import standalone_sites as _implementation

sys.modules[__name__] = _implementation
