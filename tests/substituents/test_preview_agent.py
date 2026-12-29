"""Synthetic drawing actions. No external calls, files or real compounds."""

from copy import deepcopy
import json

import pytest

from markush.agents import preview_agent as agent
from markush.contracts import DrawingPreview
from tests.substituents.test_conditional_lessons import make_lesson_batch


@pytest.fixture(scope="module")
def drawing():
    return make_lesson_batch()


def simulate(drawing, model=False, **overrides):
    trial, records = drawing
    body = DrawingPreview(job_id="secret_job", expected_head=None, **overrides)
    return agent.analyze(
        "secret_batch", None, records, None, {}, [], trial, body, model=model, fresh=lambda: True
    )


def test_partition_and_local_verified(drawing, monkeypatch):
    trial, _ = drawing
    original = deepcopy(trial)
    monkeypatch.setattr(agent, "request_advice", lambda *a, **k: pytest.fail("offline"))
    result = simulate(drawing)
    assert trial == original
    assert len(result["groups"]) >= 2
    ids = [i for g in result["groups"] for i in g["ids"]]
    assert len(set(ids)) == len(ids)
    assert any(len(g["ids"]) > 1 for g in result["groups"])
    assert all(o["picks"] for g in result["groups"] for o in g["options"])
    assert result["combined"] and not result["used_model"]
    assert set(result["combined"]["ids"]) == set(ids)
    assert "preview_id" not in result


def test_blocked_and_earlier_decisions_stay_separate(drawing):
    trial = deepcopy(drawing[0])
    for field, key in zip(
        ("protected_ids", "excluded_ids", "undoable_ids", "previous_batch_ids"), ("M0", "M1", "M2", "M3")
    ):
        trial[field] = [key]
    rows = [i for g in agent.group_cases(trial) for i in g["ids"]]
    assert not set(rows).intersection({"M0", "M1", "M2", "M3"})
    assert agent.group_cases({**trial, "positions": {"landing": [4]}}) == []
    assert agent.group_cases({**trial, "network": {"blocked": True}}) == []


def test_only_anonymous_menu_and_safe_fallback(drawing, monkeypatch):
    trial, _ = drawing
    seen = []

    def request(prompt, fresh, validate, **kwargs):
        seen.append(prompt)
        assert all(s not in prompt for s in ("secret_job", "secret_batch", trial["core"], "M0", "[*", "R17"))
        assert validate({"choices": [True], "first": "atom"}) is None
        assert validate({"choices": [0], "first": "invent"}) is None
        assert validate({"choices": [999], "first": "none"}) is None
        n = len(json.loads(prompt.splitlines()[-1])["groups"])
        return validate({"choices": [1] * n, "first": "none"})

    monkeypatch.setattr(agent, "request_advice", request)
    answer = simulate(drawing, True)
    assert len(seen) == 1 and answer["used_model"]
    assert all(g["recommended"] == 1 for g in answer["groups"])
    monkeypatch.setattr(agent, "request_advice", lambda *a, **k: {"warning": "bad"})
    result = simulate(drawing, True)
    assert not result["used_model"] and result["warning"] and result["groups"]


def test_explicit_instruction_and_active_lock_never_invoke_advice(drawing, monkeypatch):
    monkeypatch.setattr(agent, "request_advice", lambda *a, **k: pytest.fail("do not bypass user choices"))
    assert not simulate(drawing, True, instruction="保留骨架")["groups"]
    assert not simulate(drawing, True, lock=True)["groups"]


def test_cross_family_positions_require_distinct_per_row_proof():
    trial = {"families": [], "position_choices": []}
    # No cross-family equality of option numbers is assumed.
    for i, k in enumerate(("a", "b", "same", "missing")):
        trial["families"].append(
            dict(
                ids=[k],
                key=f"F{i}",
                options=[dict(key=option, assignments={k: ["R1=" + option]}) for option in ("m", "n")],
            )
        )
    trial["position_choices"] = [
        dict(title="cut left", options_by_id=dict(a="m", b="n", same="n", missing="m")),
        dict(title="cut right", options_by_id=dict(a="n", b="m", same="n")),
    ]
    first = agent.group_cases(trial)[0]
    assert first["ids"] == ["a", "b"]
    assert first["options"][0]["picks"] == [
        dict(family="F0", option="m", ids=["a"]),
        dict(family="F1", option="n", ids=["b"]),
    ]
    assert sum(len(g["ids"]) for g in agent.group_cases(trial)) == 4
