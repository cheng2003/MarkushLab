"""Separate the chemistry evidence of a fixed input from wall-clock search variability."""

import json

import pytest

from markush.chemistry import import_csv
from scripts.diagnostics import design_search as trace


def sample():
    return import_csv(b"id,SMILES\nsensitive-01,CCO\nsensitive-02,CCN\n", retain_unspecified=True)


def test_fixed_trace_checks_ids_and_never_uses_search(monkeypatch):
    monkeypatch.setattr(trace, "scaffold_candidates", lambda *a, **kw: pytest.fail("unexpected search"))
    rows = sample()
    fixed = {"core": "CC[*:1]", "x_sites": None, "atom_choices": None}
    before = trace.audit(rows, fixed=fixed)
    assert before == trace.audit(rows, fixed=fixed)
    assert before["result"]["replay"]["first_auto"] == 2
    assert before["result"]["replay"]["incorrect"] == 0
    changed = trace.audit(rows[::-1], fixed=fixed)
    assert before["ordered_input"] != changed["ordered_input"]
    assert before["result"]["assignments"] != changed["result"]["assignments"]
    output = json.dumps(before)
    assert all(value not in output for value in ("sensitive-01", "CCO", "CC[*:1]"))


def test_trace_observes_search_without_changing_its_budget_or_leaking_partial_data(monkeypatch):
    calls = []

    def experiment(*, budget):
        calls.append(budget)
        return dict(proposals=[], limited=True)

    monkeypatch.setattr(trace.comparison, "experiment", experiment)

    def search(payload, *args, previous=None):
        trace.comparison.experiment(budget=0.25 if previous is None else 0)
        return dict(
            shelf=dict(
                status="limited", limited=True, options=[], search=dict(attempted=3, private="sensitive-01")
            )
        )

    monkeypatch.setattr(trace, "scaffold_candidates", search)
    out = trace.audit(sample(), extend=True)
    assert trace.comparison.experiment is experiment
    assert [r["resumed"] for r in out["rounds"]] == [False, True, True]
    assert [r["intensity"] for r in out["rounds"]] == ["standard", "standard", "extended"]
    assert calls == [0.25, 0, 0]
    assert [r["trials"][0]["budget"] for r in out["rounds"]] == calls
    assert out["result"] is None
    assert "sensitive-01" not in json.dumps(out)


def test_ranking_considers_existing_and_preserves_first_minimum():
    groups = [dict(core=core) for core in ("C[*:1]", "CC[*:1]", "CCC[*:1]")]
    options = [dict(group=g, verified=[], matched=[], rank=[1], origin="sensitive-01") for g in groups[:2]]
    existing = dict(rank=[1], matched=[], verified=[])
    result = dict(shelf=dict(options=options, existing=existing), candidates=[dict(groups=groups[-1:])])
    items, winner, selected = trace.shortlist(result)
    assert winner == 0 and selected == groups[0]
    assert items[0]["origin"] == "局部试算"
    existing["rank"] = [0]
    assert trace.shortlist(result)[1:] == (2, groups[2])


def test_trace_releases_observer_on_failure():
    original = trace.comparison.experiment
    with pytest.raises(RuntimeError, match="injected"):
        with trace._trace_trials([]):
            raise RuntimeError("injected")
    assert trace.comparison.experiment is original
