"""Service process policy. Never accept an override from a browser request."""
from contextlib import contextmanager
from contextvars import ContextVar
import os


def local_only():
    # A typo in an enabled deployment flag must not open outbound calls.
    return os.getenv("MARKUSH_LOCAL_ONLY", "").strip().lower() not in {"", "0", "off", "no", "false"}


def deepseek_key():
    return "" if local_only() else os.getenv("DEEPSEEK_API_KEY", "").strip()


# Application checks are additive to a provider's own local-only, job and
# timeout checks. No permissions are kept on reusable clients or warm runners.
_checks = ContextVar("model_delivery_checks", default=())
_deadline = ContextVar("stage1_advice_deadline", default=None)


def effective_deadline(explicit=None):
    """A nested transport may shorten a request but cannot renew it."""
    bound = _deadline.get()
    if bound is None:
        return explicit
    return bound if explicit is None else min(bound, explicit)


@contextmanager
def deadline_scope(deadline):
    token = _deadline.set(effective_deadline(deadline))
    try:
        yield
    finally:
        _deadline.reset(token)


class _DeliveryStopped(Exception):
    """Keep a denied delivery out of transport retry and parsing fallbacks."""


@contextmanager
def delivery_scope(check):
    """Bind a raising validator to this operation, including nested calls."""
    token = _checks.set((*_checks.get(), check))
    try:
        check()
        yield
    except _DeliveryStopped as stopped:
        raise stopped.__cause__ from None
    finally:
        _checks.reset(token)


def check_delivery():
    for check in _checks.get():
        try:
            check()
        except Exception as exc:
            raise _DeliveryStopped() from exc
