"""Shared transport for bounded suggestions. Domain validators own all allowed choices."""
import logging
import os

from markush.agents.providers import workbuddy_sdk
from markush.agents.model_policy import local_only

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
    for attempt in range(2):
        if not before_send():
            return {"warning": stale}
        try:
            reply, _ = workbuddy_sdk.complete(prompt, timeout=45, retries=0, before_send=before_send)
        except workbuddy_sdk.WorkBuddySDKError:
            log.warning("Workspace advice unavailable on attempt %d", attempt + 1)
            return {"warning": unavailable}
        if not before_send():
            return {"warning": expired or stale}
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
