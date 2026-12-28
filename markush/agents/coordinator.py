"""One local lifetime per decision. No shared grants, prompts or project data."""

from collections.abc import Callable
from dataclasses import dataclass
import logging
from time import monotonic
from types import MappingProxyType

from markush.infrastructure import ai_preview
from .model_policy import deadline_scope
from .providers import workbuddy_sdk

CompletionError = workbuddy_sdk.WorkBuddySDKError


@dataclass(frozen=True)
class Policy:
    turns: int
    seconds: int
    timeout: int
    trials: int = 0
    brief: bool = False


# A task cannot ask the browser to fund another round or choose a new provider.
POLICIES = MappingProxyType(
    {
        "lesson": Policy(3, 75, 28, brief=True),
        "lesson_question": Policy(1, 45, 35, brief=True),
        "lesson_compare": Policy(1, 60, 48, brief=True),
        "network": Policy(2, 70, 32, brief=True),
        "advice": Policy(2, 90, 45),
        "representatives": Policy(3, 90, 45),
        "chain": Policy(3, 75, 30, 5, brief=True),
        "layout": Policy(2, 240, 240),
    }
)


class Stopped(Exception):
    def __init__(self, late=False):
        self.late = late
        super().__init__("当前任务已停止。")


class Task:
    """Own the ceiling. Domain code decides whether another action is useful."""

    def __init__(
        self, operation: str, fresh: Callable[[], bool] = lambda: True, *, clock=monotonic, began=None
    ):
        self.operation = operation
        self.policy = POLICIES[operation]
        self.fresh, self.clock = fresh, clock
        self.began = clock() if began is None else began
        self.deadline = self.began + self.policy.seconds
        self.attempts = 0
        self.stopped = False

    def current(self):
        if ai_preview.stop_before_turn():
            self.stopped = True
            raise ai_preview.PreviewCancelled()
        if self.stopped or self.clock() >= self.deadline or not self.fresh() or self.clock() >= self.deadline:
            self.stopped = True
            return False
        return True

    def start(self):
        if self.attempts >= self.policy.turns or not self.current():
            return False
        self.attempts += 1
        return True

    def metrics(self):
        return dict(
            operation=self.operation,
            attempts=self.attempts,
            elapsed_ms=round((self.clock() - self.began) * 1000),
            stopped=self.stopped,
        )

    @property
    def model(self):
        return "deepseek-v4-pro" if self.operation == "lesson_compare" else workbuddy_sdk.MODEL

    def complete(self, prompt):
        if not self.start():
            raise Stopped()
        options = dict(
            timeout=self.policy.timeout,
            deadline=self.deadline,
            retries=0,
            before_send=self.current,
            model=self.model,
        )
        if self.policy.brief:
            options["thinking"] = "disabled"
        try:
            # The legacy ranking channel is injectable. Keep the original callback
            # identity and keyword contract, with a context-local transport bound.
            if self.operation == "advice":
                with deadline_scope(self.deadline):
                    response = workbuddy_sdk.complete(
                        prompt, timeout=self.policy.timeout, retries=0, before_send=self.fresh
                    )
            else:
                response = workbuddy_sdk.complete(prompt, **options)
            if not self.current():
                raise Stopped(late=True)
            return response
        finally:
            logging.getLogger(__name__).info("Stage 1 advice attempt %s", self.metrics())
