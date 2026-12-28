"""One bounded WorkBuddy conversation per explicitly requested comparison."""
from contextlib import contextmanager, ExitStack
from time import monotonic

from markush.infrastructure import ai_preview
from .model_policy import check_delivery
from .providers import workbuddy_sdk as sdk


class _Channel:
    def __init__(self, stack, keys):
        self._stack, self._keys = stack, keys
        self.task = None
        self.queue_ms = 0

    def start(self, deadline):
        began = monotonic()
        try:
            self._stack.enter_context(sdk.GATE.slot(deadline=deadline))
        finally:
            self.queue_ms += round(1000*(monotonic()-began))
        self.task = sdk.TaskSession(sdk._next_key(self._keys), "chain")
        self._stack.callback(self.task.close)

    def complete(self, prompt, *, deadline, timeout, before_send=None, **_):
        end = min(monotonic()+timeout, deadline)
        try:
            if not self.task:
                self.start(end)
            check_delivery()
            output, meta = self.task.request(prompt, None, end, before_send=before_send)
            return output, {**meta, "queue_ms": self.queue_ms if self.task.turn == 1 else 0}
        except OSError:
            raise sdk.WorkBuddySDKError("当前轮次未在时限内完成。") from None


@contextmanager
def comparison_channel(enabled, deadline):
    """Overlap a free channel's handshake with local checks. Queue only once if busy."""
    with ExitStack() as stack:
        channel = None
        if enabled and sdk.available() and (keys := sdk.api_keys()):
            channel = _Channel(stack, keys)
            try:
                channel.start(min(deadline, monotonic()+0.01))
            except sdk.WorkBuddySDKError:
                pass
            except OSError:
                # No message was sent. Keep the private channel for one lazy
                # start, never fall back to a blocking one-shot subprocess.
                stack.close()
            ai_preview.set_stage("local")
        yield channel
