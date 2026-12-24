"""Compatibility alias for markush.exports.claim_readback."""
import sys

from markush.exports import claim_readback as _implementation

sys.modules[__name__] = _implementation
