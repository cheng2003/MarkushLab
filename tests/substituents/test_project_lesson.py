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
    for family in trial["families"]:
        for option in family["options"]:
            if (family["key"], option["key"]) == (pick["family"], pick["option"]):
                option["suggested_ids"].append("M0")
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


def test_new_inquiry_refuses_missing_partial_and_sensitive_origins(batch, monkeypatch):
    from markush.revisions.conflicts import Stage1Conflict

    trial, records = batch
    ids = ["M0", "M4"]
    picks = [choice(trial, "M0"), choice(trial, "M4", "仅氮")]
    calls = []

    def complete(*args, **kw):
        calls.append(1)
        return '{"choice":0}', {}

    monkeypatch.setattr(workbuddy_sdk, "complete", complete)
    for fields in [{}, {"manual_ids": []}, {"manual_ids": ["M0"]}, {"manual_ids": ids, "detail": "优先 M0 和 M4"},
                   {"manual_ids": ids, "detail": "参考 [*:1]CC"}]:
        text = "归纳示范" + ("，" + fields.pop("detail") if "detail" in fields else "")
        body = DrawingLesson(job_id="current", expected_head=None, instruction=text, selections=picks,
                             example_ids=ids, use_model=True, consent=True, refine=True, **fields)
        try:
            answer = learn("batch", None, records, None, {}, [], trial, body, lambda: True)
        except Stage1Conflict:
            continue
        assert not answer.get("analysis", {}).get("question")
    assert not calls


def test_expired_during_last_candidate_never_sent(monkeypatch):
    from markush.substituents.drawing import project_question as planner

    clock = [0]
    monkeypatch.setattr(planner, "monotonic", lambda: clock[0])

    def evaluate(k, option, facts):
        if k == "last":
            clock[0] = 8
        return True

    monkeypatch.setattr(planner, "compile_rule", lambda *a: (evaluate, "late"))
    rows = {k: (None, {"option": {}}) for k in ["first", "second", "last"]}
    examples = dict(first="option", second="option")
    assert not planner.candidates(rows, {"last"}, examples, {}, None, None, None)


def test_history_requires_unchanged_saved_choices_and_exclusions(batch, monkeypatch):
    trial, records = deepcopy(batch)
    monkeypatch.setattr(workbuddy_sdk, "complete", lambda *a, **kw: pytest.fail("no network"))
    history = {}
    picks = []
    for key in ["M0", "M1"]:
        pick = choice(trial, key)
        picks.append(pick)
        opt = next(o for f in trial["families"] if f["key"] == pick["family"]
                   for o in f["options"] if o["key"] == pick["option"])
        parts = opt["assignments"][key]
        opt["suggested_ids"].append(key)
        history[key] = dict(drawing=drawing_key(trial), before=None, chosen=list(combo_key(parts)),
                            state=dict(formula={"core": trial["core"]}, name="saved", parts=parts))
    trial["undoable_ids"] = list(history)
    trial["excluded_ids"] = ["M3"]

    def replay(selections, **kwargs):
        body = DrawingLesson(job_id="current", expected_head="saved", instruction="沿用上次示范",
                             selections=selections, manual_ids=[], **kwargs)
        return learn("batch", None, records, None, history, [], trial, body, lambda: True)

    assert "M2" in replay(picks)["ids"]
    assert "M2" in replay(picks, excluded_ids=["M3"])["ids"]
    assert not replay(picks[:1]).get("picks")
    assert not replay(picks, excluded_ids=[]).get("picks")
    assert not replay(picks[:1], excluded_ids=["M3", "M1"]).get("picks")
    assert not replay(picks + [choice(trial, "M2")]).get("picks")
    trial["position_choices"] = [dict(id="position", options_by_id={"M1": picks[1]["option"]})]
    assert not replay(picks, position_pick=dict(strategy="position", ids=["M1"])).get("picks")
    del history["M1"]["before"]
    assert not replay(picks).get("picks")


def test_numeric_ids_do_not_match_digits_in_a_valid_site(batch, monkeypatch):
    trial, records = batch
    calls = []

    def answer(prompt, **options):
        calls.append(prompt)
        return '{"choice":0}', {}

    monkeypatch.setattr(workbuddy_sdk, "complete", answer)
    for identifier in ["1", "17", "R17"]:
        source = (trial, [*records, {"id": identifier}])
        result = request(source, "归纳示范，优先保留R17", ["M0", "M4"], True)
        assert bool(result.get("analysis", {}).get("question")) == (identifier != "R17")
        rejected = request(source, "归纳示范，优先保留R17和" + identifier, ["M0", "M4"], True)
        assert not rejected.get("analysis", {}).get("question")
    assert len(calls) == 2


def test_inquiry_distinguishes_display_names_from_row_identifiers(batch, monkeypatch):
    trial, records = deepcopy(batch)
    trial["site_labels"].update(R4="R17", R17="Left")
    sent = []

    def reply(prompt, **kw):
        sent.append(prompt)
        return '{"choice":0}', {}

    monkeypatch.setattr(workbuddy_sdk, "complete", reply)
    for identifier in ["R17", "R4", "Left", "1", "17", "R1", "A01"]:
        source = (trial, [*records, {"id": identifier}])
        allowed = identifier not in {"R17", "R4", "Left"}
        result = request(source, "归纳示范，优先保留R17和Left", ["M0", "M4"], True)
        assert bool(result.get("analysis", {}).get("question")) == allowed
    assert len(sent) == 4
    assert all("Left" not in prompt for prompt in sent)


def test_mixed_ids_cannot_hide_in_preferences_or_aliases(batch, monkeypatch):
    trial, records = deepcopy(batch)

    def reject(*args, **kwargs):
        pytest.fail("preference containing a record ID must not leave the project")

    monkeypatch.setattr(workbuddy_sdk, "complete", reject)
    for key, text in [
        ("甲组R17", "优先保留甲组R17"),
        ("1R17", "优先保留1R17"),
        ("R17组", "优先保留R17组"),
        ("十七", "参考十七"),
        ("17", "保留R17和17"),
        ("17", "保留R17，第17条"),
    ]:
        source = (trial, [*records, {"id": key}])
        request(source, "归纳示范，" + text, ["M0", "M4"], True)
    trial["site_labels"].update(R4="R17", R17="Left")
    for key in ["甲组Left", "甲组R17", "甲组R4", "R17", "Left"]:
        source = (trial, [*records, {"id": key}])
        request(source, "归纳示范，优先甲组Left和甲组R17", ["M0", "M4"], True)
