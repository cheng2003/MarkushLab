"""Shared transport for bounded suggestions. Domain validators own all allowed choices."""
import logging
import os

from markush.agents.providers import workbuddy_sdk
from markush.agents.model_policy import local_only
from markush.agents.coordinator import Task, Stopped

log = logging.getLogger(__name__)

# Only server code chooses a feature. An absent or misspelled switch fails closed.
FEATURES = ("representatives", "assignments", "merge", "examples")


def can_advise(feature):
    return (feature in FEATURES and not local_only()
            and os.getenv("MARKUSH_WORKSPACE_AGENT_" + feature.upper()) == "1"
            and workbuddy_sdk.available())


def capabilities():
    return {feature: can_advise(feature) for feature in FEATURES}


def request_advice(prompt, before_send, validate, *, correction, unavailable, invalid, stale, expired=None):
    """At most one format retry. Never retry an interrupted or failed provider call."""
    task = Task("advice", before_send)
    for attempt in range(task.policy.turns):
        try:
            reply, _ = task.complete(prompt)
        except Stopped as exc:
            return {"warning": (expired or stale) if exc.late else stale}
        except (workbuddy_sdk.WorkBuddySDKError, TimeoutError):
            log.warning("Workspace advice unavailable on attempt %d", attempt + 1)
            return {"warning": unavailable}
        try:
            response = workbuddy_sdk.parse_json(reply)
        except workbuddy_sdk.WorkBuddySDKError:
            response = None
        result = validate(response)
        if result is not None:
            return result
        prompt += correction
    log.warning("Workspace advice rejected after two validation attempts")
    return {"warning": invalid}
