"""Exercise a real local trial in a new process, and test the optional transport with fakes."""

from pathlib import Path
import subprocess
import sys

import pytest


def test_local_trial_and_comparison_do_not_load_provider_or_http_adapters():
    script = """
import sys
from markush.formulas.designs import comparison, proposals, representatives
from markush import workspace_proposals, workspace_design
assert workspace_proposals is proposals and workspace_design is comparison
rows = [dict(id=str(i), line=i, key=key, problems=[])
        for i, key in enumerate(("Cc1ccccc1", "Fc1ccccc1"), 1)]
selection = representatives.AlignmentInput(lines=[1, 2], expected_head=None)
view, mols, maps = representatives.align(rows, selection, False)
trial = representatives.TrialInput(**selection.model_dump(), basis=view["basis"])
def forbidden(*args):
    raise AssertionError("a purely local trial must not check or invoke a model")
proposals.can_advise = forbidden
result = comparison.experiment(rows, trial, view, mols, maps, forbidden)
assert not result["agent"] and result["proposals"]
assert set(result["proposals"][0]["verified"]) == {"1", "2"}
from markush.chemistry import import_csv
linked = import_csv(b"ID,SMILES\\nA,OCC\\nB,OCCC\\n")
evidence, _, _ = proposals.evaluate(dict(core="O[*:1][*:2]"), linked)
assert set(evidence["verified"]) == {"A", "B"}
assert len(evidence["matched"]) == len(evidence["ambiguous"]) == 1
blocked = {"markush.api", "markush.work", "markush.storage", "markush.workspace_advice",
           "markush.agents.representative_advice", "markush.agents.providers.workbuddy_sdk",
           "docx", "httpx", "fastapi"}
group = dict(core="[*:1]c1ccccc1",name="g",assignments={"1":["C[*:1]"],"2":["F[*:1]"]})
assert comparison.compare_designs(rows, [dict(groups=[group])], lambda *_:None, goal="single")["existing"]
assert not (blocked & sys.modules.keys()), sorted(blocked & sys.modules.keys())
"""
    subprocess.run([sys.executable, "-B", "-c", script], check=True, cwd=Path(__file__).parents[2])


def _candidate():
    return dict(
        id="server-id",
        operation="R",
        atoms=[1],
        matched=["source-id"],
        ambiguous=[],
        gained=[],
        lost=[],
        fixed=3,
        labels=["R"],
        next_moves=[dict(id="X1", operation="X")],
    )


@pytest.mark.parametrize("active_before_send", [False, True])
def test_stale_advice_cannot_choose_a_candidate_or_trigger_a_retry(monkeypatch, active_before_send):
    from markush import workspace_proposals as legacy
    from markush.agents.providers import workbuddy_sdk

    assert legacy.workbuddy_sdk is workbuddy_sdk
    calls = []
    active = iter([active_before_send, False])

    def complete(prompt, **kwargs):
        calls.append(prompt)
        assert "source-id" not in prompt and "server-id" not in prompt
        return '{"action":"A1","reason":"valid choice","next":"X1"}', {}

    monkeypatch.setattr(legacy, "can_advise", lambda feature: feature == "representatives")
    monkeypatch.setattr(legacy.workbuddy_sdk, "complete", complete)
    result = legacy.rank_proposals([_candidate()], lambda: next(active))
    assert "warning" in result and "action" not in result
    assert len(calls) == int(active_before_send)


def test_no_model_choice_for_lost_baseline_or_disabled_capability(monkeypatch):
    from markush import workspace_proposals as legacy

    def forbidden(*args, **kwargs):
        pytest.fail("ineligible trial reached external transport")

    monkeypatch.setattr(legacy.workbuddy_sdk, "complete", forbidden)
    monkeypatch.setattr(legacy, "can_advise", lambda _: False)
    assert "warning" in legacy.rank_proposals([_candidate()], lambda: True)
    monkeypatch.setattr(legacy, "can_advise", lambda _: True)
    unsafe = dict(_candidate(), lost_baseline=["source-id"])
    assert "warning" in legacy.rank_proposals([unsafe], lambda: True)


def test_shared_drawing_rules_keep_legacy_callers_and_conflicting_edits_consistent():
    from markush import stage1_changes, stage1_drawing
    from markush.revisions.conflicts import Stage1Conflict
    from markush.substituents.drawing import ownership

    assert stage1_changes.Stage1Conflict is Stage1Conflict
    assert stage1_drawing._for_drawing is ownership.for_drawing
    assert stage1_drawing._merge is ownership.merge_assignments
    assert stage1_drawing.history_protection is ownership.history_protection
    with pytest.raises(stage1_changes.Stage1Conflict):
        ownership.merge_assignments(None, {}, {}, set(), {})
