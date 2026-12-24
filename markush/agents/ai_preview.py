"""Request-scoped signals for read-only UI previews. Workers and saves have no signal."""
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from threading import Event


class PreviewCancelled(Exception):
    """A terminal condition, never a model error or a reason to retry."""


@dataclass
class Preview:
    stopped: Event = field(default_factory=Event)
    stage: str = "local"
    disconnected: Callable[[], bool] | None = None


_current = ContextVar("stage1_preview", default=None)


@contextmanager
def bind(preview):
    token = _current.set(preview)
    try:
        checkpoint()
        yield
    finally:
        _current.reset(token)


def cancelled():
    preview = _current.get()
    return preview is not None and preview.stopped.is_set()


def stop_before_turn():
    """A fast tool result can arrive between periodic disconnection checks."""
    preview = _current.get()
    if preview and preview.disconnected and not preview.stopped.is_set() and preview.disconnected():
        preview.stopped.set()
    return cancelled()


def checkpoint():
    if cancelled():
        raise PreviewCancelled()


def set_stage(stage):
    checkpoint()
    if preview := _current.get():
        preview.stage = stage
