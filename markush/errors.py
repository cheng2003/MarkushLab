"""Domain exceptions safe for HTTP clients."""


class InvalidInput(ValueError):
    """An explicit validation failure with a user-facing, non-sensitive message."""
