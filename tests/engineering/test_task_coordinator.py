"""The same request budget follows every attempt. No network or real inputs."""

import pytest

from markush.agents import ai_preview, coordinator
from markush.agents.model_policy import deadline_scope, effective_deadline
from markush.agents.providers import workbuddy_sdk
from markush.workspace_advice import request_advice


@pytest.mark.parametrize(
    "kind,turns,span",
    [("network", 2, 70), ("lesson", 3, 75), ("advice", 2, 90), ("layout", 2, 240), ("chain", 3, 75)],
)
def test_one_deadline_and_finite_turns(kind, turns, span):
    now = [5]
    task = coordinator.Task(kind, clock=lambda: now[0])
    assert task.deadline == span + 5 and task.policy.turns == turns
    for _ in range(turns):
        assert task.start()
        now[0] += 1
    assert not task.start() and task.attempts == turns
    now[0] = 10 + span
    assert not task.current()
    assert coordinator.Task(kind, clock=lambda: now[0]).attempts == 0


def test_call_checks_wait_cancellation_and_late_response(monkeypatch):
    now = [0]
    grant = [True]
    task = coordinator.Task("lesson", lambda: grant[0], clock=lambda: now[0])

    def late(prompt, **options):
        assert options["deadline"] == 75 and options["timeout"] == 28 and options["retries"] == 0
        assert options["model"] == workbuddy_sdk.MODEL and options["before_send"]()
        now[0] = 76
        assert not options["before_send"]()
        return "bad", {}

    monkeypatch.setattr(workbuddy_sdk, "complete", late)
    with pytest.raises(coordinator.Stopped):
        task.complete("private")
    assert not task.current()
    assert "private" not in repr(task.metrics())
    grant[0] = False
    denied = coordinator.Task("lesson", lambda: grant[0])
    with pytest.raises(coordinator.Stopped):
        denied.complete("private")
    assert not denied.attempts
    with (
        pytest.raises(ai_preview.PreviewCancelled),
        ai_preview.bind(ai_preview.Preview(disconnected=lambda: True)),
    ):
        coordinator.Task("lesson").complete("x")


def test_stale_or_late_advice_keeps_work_and_never_retries(monkeypatch):
    granted = [True]
    calls = []

    def response(prompt, **kw):
        calls.append(effective_deadline())
        assert kw["before_send"]()
        granted[0] = False
        assert not kw["before_send"]()
        return "{}", {}

    monkeypatch.setattr(workbuddy_sdk, "complete", response)
    result = request_advice(
        "x",
        lambda: granted[0],
        lambda _: pytest.fail("late"),
        correction="fix",
        unavailable="offline",
        invalid="bad",
        stale="stale",
        expired="expired",
    )
    assert result == {"warning": "expired"} and len(calls) == 1 and calls[0] is not None
    assert effective_deadline() is None


def test_correction_does_not_extend_a_request(monkeypatch):
    calls = []

    def reply(prompt, **kw):
        calls.append(dict(kw, deadline=effective_deadline()))
        return "{}", {}

    monkeypatch.setattr(workbuddy_sdk, "complete", reply)
    result = request_advice(
        "x",
        lambda: True,
        lambda _: None,
        correction="fix",
        unavailable="offline",
        invalid="bad",
        stale="stale",
    )
    assert result == {"warning": "bad"}
    assert len(calls) == 2 and calls[0]["deadline"] == calls[1]["deadline"]
    assert all(c["retries"] == 0 for c in calls)
    assert calls[0]["deadline"] is not None and effective_deadline() is None


def test_nested_or_failed_request_restores_deadline():
    with deadline_scope(12):
        with pytest.raises(ValueError), deadline_scope(20):
            assert effective_deadline(18) == 12 and effective_deadline(8) == 8
            raise ValueError()
        assert effective_deadline() == 12
    assert effective_deadline() is None
