"""Compatibility alias for markush.claims.prior_art."""
import sys

from markush.claims import prior_art as _implementation

sys.modules[__name__] = _implementation
