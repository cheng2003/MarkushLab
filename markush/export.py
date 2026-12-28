"""Legacy draft entry point. Look up old overrides only at the supported call sites."""


def resolve_hook(name, default):
    # No imports of the renderer during a pure claim audit. A restored legacy
    # alias must not shadow a replacement of the canonical dependency.
    value = globals().get(name)
    if value is None:
        return default
    from .exports import drafts
    return default if value is getattr(drafts, name) else value


def __getattr__(name):
    if name.startswith("__"):
        raise AttributeError(name)
    from .exports import drafts
    return getattr(drafts, name)
