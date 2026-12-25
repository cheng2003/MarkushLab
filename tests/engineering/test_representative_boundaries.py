"""Background design and HTTP comparison must share atom mapping, not transport dependencies."""

from pathlib import Path
import subprocess
import sys


def test_standalone_representatives_use_no_application_services():
    script = """
import sys
from markush.formulas.designs import representatives as engine
rows = [dict(id=str(i), line=i, key=key, problems=[])
        for i, key in enumerate(("Cc1ccccc1", "Fc1ccccc1"), 1)]
picks = engine.recommend(rows, 6)
body = engine.AlignmentInput(lines=[item["line"] for item in picks], expected_head=None)
scene, _, maps = engine.align(rows, body, False)
assert scene["basis"] == engine.align(rows, body)[0]["basis"] and all(maps)
trial = engine.TrialInput(**body.model_dump(), basis=scene["basis"])
assert not trial.use_model and trial.rounds == 1
blocked = {"markush.work", "markush.api", "markush.storage", "markush.workspace_advice",
           "markush.agents.providers.workbuddy_sdk", "fastapi", "docx"}
assert not (blocked & sys.modules.keys()), sorted(blocked & sys.modules.keys())
"""
    subprocess.run([sys.executable, "-B", "-c", script], check=True, cwd=Path(__file__).parents[2])


def test_http_and_legacy_imports_share_alignment_cache_and_model_contract():
    from markush import workspace_compare, workspace_design
    from markush.api import design_comparison as api
    from markush.formulas.designs import comparison, representatives

    assert workspace_compare is api and workspace_design is comparison
    assert api.align is comparison.align is representatives.align
    assert api._matches is representatives._matches
    assert api.rdFMCS is representatives.rdFMCS
    assert api.Selection.__module__ == "markush.workspace_compare"
    assert api.Experiment.__module__ == "markush.api.design_comparison"
    body = dict(lines=[1], expected_head=None, basis="f" * 64)
    request = api.Experiment(**body)
    trial = representatives.TrialInput(**body)
    assert isinstance(request, api.Selection)
    assert not isinstance(trial, api.Selection)
    assert request.model_dump() == trial.model_dump()
    assert "description" not in api.Experiment.model_json_schema()


def test_automatic_design_does_not_construct_http_models(monkeypatch):
    from markush.api import design_comparison as api
    from markush.formulas.designs import comparison, representatives

    def unexpected(**kwargs):
        raise AssertionError("offline design constructed an HTTP request")

    def inspect_trial(rows, body, view, mols, maps, before_send, *, budget):
        trials.append(body)
        assert type(body) is representatives.TrialInput
        assert not before_send() and not body.use_model
        return dict(proposals=[], limited=False)

    trials = []
    monkeypatch.setattr(api, "Experiment", unexpected)
    monkeypatch.setattr(api, "Selection", unexpected)
    monkeypatch.setattr(comparison, "experiment", inspect_trial)
    rows = [dict(id=str(i), line=i, key=key, problems=[]) for i, key in enumerate(("CC", "CCC"), 1)]
    comparison.compare_designs(rows, [], lambda *_: None)
    assert len(trials) == 1
