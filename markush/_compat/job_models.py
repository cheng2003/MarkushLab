"""Compatibility alias for markush.jobs.models."""
import sys

from markush.jobs import models as _implementation

sys.modules[__name__] = _implementation
