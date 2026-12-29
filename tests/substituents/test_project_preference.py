"""Only an explicit, verified project preference may be replayed, always locally."""

from copy import deepcopy
import json

import pytest
from pydantic import ValidationError

from markush.chemistry import import_csv
from markush.contracts import DrawingLesson
from markush.substituents.drawing import lesson
from markush.substituents.drawing.catalog import catalog
from markush.substituents.drawing.scratch import job_payload
from tests.support.drawing_batch import csv
from tests.support.lesson_menu import choice
from tests.substituents.test_conditional_lessons import make_lesson_batch

SCOPE = ("project-unit", "author-unit")


@pytest.fixture(scope="module", name="batch")
def synthetic_menu():
    return make_lesson_batch()


def run(batch, ids=(), *, scope=SCOPE, instruction="", **kwargs):
    trial, records = batch
    manual = [choice(trial, k, "仅氮" if k == "M4" else "仅醚氧") for k in ids]
    body = DrawingLesson(
        job_id="new-preview",
        expected_head=None,
        instruction=instruction,
        selections=manual,
        manual_ids=ids,
        example_ids=ids,
        coach=True,
        **kwargs,
    )
    return lesson.learn("batch-unit", None, records, None, {}, [], trial, body, lambda: True, scope=scope)


@pytest.mark.parametrize(
    ("ids", "instruction"),
    [
        (["M0", "M1"], ""),
        (["M0", "M4"], "按示范分组"),
        (["M0", "M4"], "R17、R4按示范的重原子数"),
    ],
)
def test_only_anonymous_rule_features_and_fresh_local_reprojection(batch, ids, instruction, monkeypatch):
    monkeypatch.setattr(lesson, "request_advice", lambda *_: pytest.fail("must stay local"))
    issued = run(batch, ids, instruction=instruction)
    rule = issued["project_rule"]
    encoded = json.dumps(rule, ensure_ascii=False)
    assert set(rule) == {"groups", "sites", "basis"}
    for secret in ("M0", "M1", "M4", "project-unit", "author-unit", "[*:", "consent", "示范", "醚氧"):
        assert secret not in encoded
    replay = run(batch, project_rule=rule)
    assert not replay["used_model"] and replay["rule_description"] and replay["examples"] == []
    assert set(replay["ids"]) == set(issued["ids"]) | set(ids)
    held = run(batch, project_rule=rule, held_ids=[ids[0]], excluded_ids=[ids[1]])
    assert set(held["ids"]) == set(issued["ids"])
    monkeypatch.setattr(lesson, "verified_cut_plan", lambda *_: False)
    assert not run(batch, project_rule=rule).get("picks")
    assert not run(batch, ids, instruction=instruction).get("project_rule")


def test_replay_on_new_records_does_not_follow_old_ids_or_generalize_element_changes(batch):
    rule = run(batch, ["M0", "M1"])["project_rule"]
    # New para substituents, new IDs, one longer linker and an opposite cut environment.
    fresh = ["OCCc2ccc(Br)cc2", "OCCCCc2ccc(OC)cc2", "NCCc2ccc(Br)cc2"]
    records = import_csv(csv(fresh).replace(b"\nM", b"\nNew"), retain_unspecified=True)
    group = dict(core=batch[0]["core"], x_sites=None, atom_choices=None)
    trial = catalog(job_payload(group, None, False, "", records, dict(history={}, protected=[])))
    body = DrawingLesson(job_id="other-job", expected_head=None, coach=True, project_rule=rule)
    replay = lesson.learn("other-batch", None, records, None, {}, [], trial, body, lambda: True, scope=SCOPE)
    assert set(replay["ids"]) == {"New0", "New1"}
    assert replay["remaining"] == 1 and not replay["examples"] and not replay["used_model"]


def test_replay_requires_same_account_project_and_drawing_and_current_manual_agreement(batch):
    rule = run(batch, ["M0", "M1"])["project_rule"]
    for scope in (("project-unit", "someone"), ("other", "author-unit"), None):
        assert not run(batch, project_rule=rule, scope=scope).get("picks")
    altered = deepcopy(batch)
    altered[0]["site_labels"]["R17"] = "other site"
    assert not run(altered, project_rule=rule).get("picks")
    assert not run(batch, ["M4"], project_rule=rule).get("picks")
    damaged = deepcopy(rule)
    damaged["groups"][0].pop()
    assert not run(batch, project_rule=damaged).get("picks")


def test_explicit_manual_provenance_and_no_user_text_or_grant_replay(batch):
    assert not run(batch, ["M0"]).get("project_rule")
    assert not run(batch, ["M0", "M4"]).get("project_rule")
    rule = run(batch, ["M0", "M1"])["project_rule"]
    for fields in (
        {"instruction": "归纳示范"},
        {"consent": True},
        {"refine": True, "consent": True, "use_model": True},
        {"project_rule": dict(rule, consent=True)},
    ):
        with pytest.raises(ValidationError):
            DrawingLesson(job_id="new", expected_head=None, coach=True, **{"project_rule": rule, **fields})
    with pytest.raises(ValidationError):
        DrawingLesson(job_id="new", expected_head=None, project_rule=rule)
