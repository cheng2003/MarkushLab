"""Compatibility alias for markush.jobs.structures."""
import sys

from markush.jobs import structures as _implementation

sys.modules[__name__] = _implementation
