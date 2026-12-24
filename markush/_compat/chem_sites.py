"""Compatibility alias for markush.chem.sites."""
import sys

from markush.chem import sites as _implementation

sys.modules[__name__] = _implementation
