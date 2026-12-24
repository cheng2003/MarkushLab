"""Compatibility alias for markush.jobs.consent."""
import sys

from markush.jobs import consent as _implementation

sys.modules[__name__] = _implementation
