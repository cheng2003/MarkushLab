"""Project lessons require a separate, explicit local decision before applying."""

import json
from copy import deepcopy
import pytest

from markush.substituents.drawing.lesson import learn
from markush.substituents.drawing.identity import drawing_key
from markush.revisions.mutations import combo_key
from markush.contracts import DrawingLesson
from markush import workbuddy_sdk
from tests.support.lesson_menu import choice
from tests.substituents.test_conditional_lessons import make_lesson_batch


@pytest.fixture(scope="module", name="batch")
def synthetic_menu():
    return make_lesson_batch()


def request(batch, text, examples, ai=False, history=None, fresh=lambda: True):
    trial, records = batch
    picks = [choice(trial, key, "仅氮" if key == "M4" else "仅醚氧") for key in examples]
    body = DrawingLesson(
        job_id="private-job",
        expected_head="saved" if history else None,
        instruction=text,
        selections=picks,
        manual_ids=[] if history else examples,
        example_ids=[] if history else examples,
        use_model=ai,
        consent=ai,
        refine=ai,
    )
    return learn("private-batch", None, records, None, history or {}, [], trial, body, fresh)


def test_explicit_scoped_history_never_contacts_model(batch, monkeypatch):
    trial, records = deepcopy(batch)
    pick = choice(trial, "M0")
    parts = next(
        o["assignments"]["M0"]
        for f in trial["families"]
        if f["key"] == pick["family"]
        for o in f["options"]
        if o["key"] == pick["option"]
    )
    formula = {"core": trial["core"]}
    saved = dict(
        drawing=drawing_key(trial),
        before=None,
        chosen=list(combo_key(parts)),
        state=dict(formula=formula, name="saved", parts=parts),
    )
    trial["undoable_ids"] = ["M0"]
    monkeypatch.setattr(workbuddy_sdk, "complete", lambda *a, **kw: pytest.fail("history must stay local"))

    def use(entry):
        return request((trial, records), "沿用上次示范", ["M0"], True, {"M0": entry})

    r = use(saved)
    assert "M1" in r["ids"] and r["examples"] == ["M0"] and not r["used_model"]
    for change in [
        dict(manual_confirmation=True),
        dict(state=None),
        dict(before="invalid", state={}),
        dict(origin_unverified=True),
        dict(batch_source=True),
        dict(drawing="elsewhere"),
        dict(excluded=True),
    ]:
        assert not use({**saved, **change}).get("picks")


def test_model_asks_only_about_a_supported_hypothesis(batch, monkeypatch):
    sent = []

    def respond(prompt, **kw):
        assert kw["before_send"]() and kw["retries"] == 0
        assert all(v not in prompt for v in ["M0", "M4", "[*:", "private-job", "private-batch"])
        sent.append(kw["model"])
        return json.dumps({"choice": 0}), {}

    monkeypatch.setattr(workbuddy_sdk, "complete", respond)
    r = request(batch, "归纳示范", ["M0", "M4"], True)
    assert len(sent) == 1 and not r.get("picks") and not r.get("ids")
    q = r["analysis"]["question"]
    assert q["count"] and q["instruction"]
    result = request(batch, q["instruction"], ["M0", "M4"])
    assert len(result["ids"]) == q["count"] and not result["used_model"]
    assert not request(batch, "归纳示范", ["M0"], True).get("picks") and len(sent) == 1


@pytest.mark.parametrize(
    "reply",
    ['{"choice":true}', '{"choice":88}', '{"choice":0,"ids":["M1"]}', '{"choice":0,"choice":1}', "{}"],
)
def test_reject_untrusted_planner_actions(batch, reply, monkeypatch):
    monkeypatch.setattr(workbuddy_sdk, "complete", lambda *a, **kw: (reply, {}))
    report = request(batch, "归纳示范", ["M0", "M4"], True)
    assert not report.get("picks") and not report.get("analysis", {}).get("question")


def test_cancelled_response_does_not_become_a_question(batch, monkeypatch):
    active = [True]

    def stop(prompt, **kw):
        active[0] = False
        return '{"choice":0}', {}

    monkeypatch.setattr(workbuddy_sdk, "complete", stop)
    report = request(batch, "归纳示范", ["M0", "M4"], True, fresh=lambda: active[0])
    assert not report.get("picks") and not report["analysis"]["question"]


def test_simple_and_hard_comparisons_only_receive_summary(batch, monkeypatch):
    from markush.substituents.drawing.project_question import propose

    calls = []

    def reply(prompt, **kw):
        calls.append(kw["model"])
        assert kw["before_send"]() and "secret" not in prompt
        return '{"choice":-1}', {}

    monkeypatch.setattr(workbuddy_sdk, "complete", reply)
    choices = [
        dict(summary=dict(sites=[s], unique=1, menus=1), instruction="secret") for s in ["R1", "R2", "R3"]
    ]
    for offered, intent in [(choices, ""), (choices[:1], "比较"), (choices, "保留最外侧")]:
        assert not propose(offered, intent, lambda: True)["analysis"]["question"]
    assert calls == [workbuddy_sdk.MODEL, workbuddy_sdk.MODEL, "deepseek-v4-pro"]
    assert not propose(choices, "", lambda: False)["analysis"]["question"]
    assert len(calls) == 3
