"""Offline advisory trials. Local chemistry, grants and each response are real boundaries."""

import json

import pytest
from markush import workbuddy_sdk
from markush.agents import ai_preview
from markush.chemistry import import_csv, normalize_markush_smiles
from markush.contracts import DrawingLesson
from markush.substituents.drawing.catalog import catalog
from markush.substituents.drawing.scratch import job_payload
from markush.substituents.drawing.lesson import learn
from tests.support.lesson_menu import CORE, TAILS, choice
from tests.support.drawing_batch import csv

TEXT = "R17取醚氧，R4取直链亚烷基，R33从环碳起"
RULE = {"R17": ["仅醚氧"], "R4": ["直链亚烷基"], "R33": ["从环碳起"]}


@pytest.fixture(scope="module")
def inputs():
    records = import_csv(csv(TAILS), retain_unspecified=True)
    group = dict(core=normalize_markush_smiles(CORE), x_sites=None, atom_choices=None)
    trial = catalog(job_payload(group, None, False, "", records, dict(history={}, protected=[])))
    return trial, records


def advise(inputs, monkeypatch, *answers, **options):
    trial, records = inputs
    sent = []

    def respond(prompt, **kwargs):
        assert kwargs["before_send"]() and kwargs["retries"] == 0
        assert not any(w in prompt for w in ("M0", "M1", "M5", "[*:", trial["core"], "job-secret"))
        answer = answers[len(sent)]
        sent.append(prompt)
        if isinstance(answer, Exception):
            raise answer
        if callable(answer):
            answer = answer()
        return (answer if isinstance(answer, str) else json.dumps(answer)), {}

    monkeypatch.setattr(workbuddy_sdk, "complete", respond)
    body = DrawingLesson(
        job_id="job-secret",
        expected_head=None,
        refine=True,
        use_model=True,
        consent=True,
        **{"instruction": TEXT, **options},
    )
    return learn("demo", None, records, None, {}, [], trial, body, lambda: True), sent


def test_compare_then_trial_only_on_checked_menus(inputs, monkeypatch):
    result, sent = advise(
        inputs,
        monkeypatch,
        {"tool": "compare", "conditions": RULE},
        {"tool": "trial", "conditions": RULE},
        held_ids=["M2"],
        excluded_ids=["M3"],
    )
    assert result["used_model"] and result["ids"] == ["M0", "M1"] and result["remaining"] == 2, result
    assert len(sent) == 2 and '"unique":2' in sent[1]
    assert len(result["analysis"]["steps"]) == 3 and result["analysis"]["turns"] == 2
    assert {i: p["option"] for p in result["picks"] for i in p["ids"]} == {
        i: choice(inputs[0], i)["option"] for i in result["ids"]
    }
    assert result["analysis"]["steps"][-1]["gained"] == result["ids"]


@pytest.mark.parametrize(
    "invalid",
    [
        {"tool": "trial", "conditions": {**RULE, "R4": ["含醚氧"]}},
        {"tool": "trial", "conditions": {"R17": ["仅醚氧"]}},
        {"tool": "trial", "conditions": RULE, "ids": ["M0"]},
        {"tool": "apply", "conditions": RULE},
        '{"tool":"trial","tool":"abstain"}',
        {"tool": "abstain"},
        TimeoutError(),
        workbuddy_sdk.WorkBuddySDKError("no connection"),
    ],
)
def test_unsupported_action_withholds_all_unverified_rows(inputs, monkeypatch, invalid):
    r, sent = advise(inputs, monkeypatch, invalid)
    assert len(sent) == 1 and not r.get("picks") and r.get("warning") and not r.get("used_model")


def test_repeat_and_no_gain_end_the_loop(inputs, monkeypatch):
    check = {"tool": "compare", "conditions": RULE}
    r, sent = advise(inputs, monkeypatch, check, check)
    assert len(sent) == 2 and not r.get("picks") and "重复" in r["analysis"]["summary"]
    r, sent = advise(
        inputs, monkeypatch, {"tool": "trial", "conditions": {"R17": ["仅醚氧"]}}, instruction="R17为醚氧"
    )
    assert len(sent) == 1 and not r.get("picks") and r["remaining"] == 6
    assert r["analysis"]["trials"] == 0


def test_separate_exception_causes_no_relaxation(inputs, monkeypatch):
    trial = inputs[0]
    r, sent = advise(
        inputs,
        monkeypatch,
        instruction="",
        selections=[choice(trial, "M0")],
        manual_ids=["M0"],
        example_ids=["M0"],
    )
    assert not sent and not r["used_model"] and r["ids"] == ["M1", "M2", "M3"]
    reasons = {k: g["reason"] for g in r["analysis"]["groups"] for k in g["ids"]}
    assert "R17" in reasons["M4"] and "氮" in reasons["M4"]
    assert "R4" in reasons["M5"] and "氧" in reasons["M5"]
    assert r["extra_count"] > 0 and r["analysis"]["turns"] == 0


def test_cancel_after_tool_result_stops_next_delivery(inputs, monkeypatch):
    preview = ai_preview.Preview()

    def cancel():
        preview.stopped.set()
        return {"tool": "compare", "conditions": RULE}

    with ai_preview.bind(preview), pytest.raises(ai_preview.PreviewCancelled):
        advise(inputs, monkeypatch, cancel)


@pytest.mark.parametrize(
    "text,terms",
    [
        (TEXT, {**RULE, "R4": ["含碳"]}),
        (TEXT, {**RULE, "R17": ["仅氧"]}),
        ("靠母核取醚氧，中间取直链亚烷基，末段从环碳起", {"R17": ["仅醚氧"]}),
        ("R17取醚氧，R4取直链亚烷基，R33从环碳起，另外要保留七个碳", RULE),
    ],
)
def test_never_reduce_an_explicit_request_to_a_weaker_word(inputs, monkeypatch, text, terms):
    result, sent = advise(inputs, monkeypatch, {"tool": "trial", "conditions": terms}, instruction=text)
    assert len(sent) <= 1 and not result.get("picks") and not result.get("used_model"), result


def test_trial_impact_and_turn_budget_are_independent(monkeypatch):
    from markush.agents.lesson_advisor import refine

    offered = {"R17": {"仅醚氧", "从醚氧起", "含醚氧"}}

    def plan(pairs):
        return {
            "ids": list(pairs),
            "picks": [dict(family="F1", option=o, ids=[i]) for i, o in pairs.items()],
            "scope_complete": True,
            "extra_count": 0,
            "remaining": 5 - len(pairs),
            "used_model": True,
            "reasons": {"仍有多种切法": ["Y"]},
        }

    base = plan({"A": "O1"})
    base["used_model"] = False

    def run(changes):
        sent = []

        def complete(prompt, **kwargs):
            word = sorted(offered["R17"])[len(sent)]
            sent.append(prompt)
            return json.dumps({"tool": "trial", "conditions": {"R17": [word]}}), {}

        monkeypatch.setattr(workbuddy_sdk, "complete", complete)
        result = refine(
            "R17取醚氧", CORE, ["R17"], offered, 0, 5, base, lambda *a: changes[len(sent) - 1], lambda: True
        )
        return result, len(sent)

    for mutated, key in (({"B": "O1"}, "lost"), ({"A": "O2", "B": "O1"}, "changed")):
        r, n = run([plan(mutated)])
        assert n == 1 and r["ids"] == ["A"] and r["analysis"]["steps"][-1][key] == ["A"]
    change = plan({"A": "O1", "B": "O2"})
    r, n = run([{**change, "scope_complete": False}])
    assert n == 1 and r["ids"] == ["A"]
    r, n = run([plan({k: "O1" for k in "ABCD"[:i]}) for i in (2, 3, 4)])
    assert n == 3 and r["ids"] == list("ABCD") and "上限" in r["analysis"]["summary"]


@pytest.mark.parametrize(
    "size", ["长度恰为7的", "含七个碳的", "2至3个碳的", "不少于七个碳的", "只带一个氟的", "任意词与"]
)
def test_embedded_qualifiers_must_be_locally_provable(inputs, monkeypatch, size):
    text = TEXT.replace("直链亚烷基", size + "直链亚烷基")
    result, sent = advise(inputs, monkeypatch, {"tool": "trial", "conditions": RULE}, instruction=text)
    assert not result.get("picks") and not result.get("used_model")
    assert len(sent) <= 1


@pytest.mark.parametrize("extra", ["长度恰为7的", "仅带一个氟的", "只有七个碳的"])
def test_legacy_model_cannot_drop_a_qualifier(inputs, monkeypatch, extra):
    trial, records = inputs

    def respond(prompt, **kwargs):
        return json.dumps(RULE), {}

    monkeypatch.setattr(workbuddy_sdk, "complete", respond)
    body = DrawingLesson(
        job_id="old",
        expected_head=None,
        use_model=True,
        consent=True,
        instruction=TEXT.replace("直链亚烷基", extra + "直链亚烷基"),
    )
    result = learn("demo", None, records, None, {}, [], trial, body, lambda: True)
    assert result.get("warning") and not result.get("picks")


@pytest.mark.parametrize(
    "extra",
    [
        RULE,
        {"R17": ["仅醚氧", "重原子数1"], "R4": ["直链亚烷基"]},
        {"R17": ["仅醚氧", "含氧"], "R4": ["直链亚烷基"], "R33": ["从环碳起"]},
    ],
)
def test_single_turn_cannot_turn_a_partial_request_into_an_unrequested_cut(inputs, monkeypatch, extra):
    trial, records = inputs

    def respond(prompt, **kwargs):
        return json.dumps(extra), {}

    monkeypatch.setattr(workbuddy_sdk, "complete", respond)
    body = DrawingLesson(
        job_id="old", expected_head=None, use_model=True, consent=True, instruction="R17为醚氧"
    )
    result = learn("demo", None, records, None, {}, [], trial, body, lambda: True)
    assert not result.get("picks") and not result.get("ids")


def test_old_and_refined_requests_reject_extra_predicates_on_a_named_site(inputs, monkeypatch):
    trial, records = inputs
    conditions = {**RULE, "R4": ["直链亚烷基", "含碳"]}
    for refine in (False, True):

        def respond(prompt, **kwargs):
            return json.dumps({"tool": "trial", "conditions": conditions} if refine else conditions), {}

        monkeypatch.setattr(workbuddy_sdk, "complete", respond)
        body = DrawingLesson(
            job_id="old", expected_head=None, use_model=True, consent=True, instruction=TEXT, refine=refine
        )
        r = learn("demo", None, records, None, {}, [], trial, body, lambda: True)
        assert r.get("warning") and not r.get("picks")
