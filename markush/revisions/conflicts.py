"""Shared domain rejection independent of change assessment and document generation."""


class Stage1Conflict(Exception):
    """A rejected edit or stale basis. Only the HTTP boundary assigns a status code."""

    def __init__(self, detail):
        super().__init__(detail)
        self.detail = detail
