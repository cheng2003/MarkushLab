"""Only disposable projects, including a deliberate missing row mapping."""
import importlib
from pathlib import Path
import sys

import pytest

from markush import chemistry
from scripts.benchmarks import drawing_review
from tests.support import workspace_v2

lab = workspace_v2.lab


@pytest.mark.parametrize("name", ["atom_sites", "bridges", "public_cases", "mixed_sites"])
def test_previous_package_loaded_by_cli(name, monkeypatch, tmp_path):
    command = importlib.import_module("scripts.benchmarks." + name)
    results = []

    def check(folder, split, module, output):
        assert module.molecule("CC").GetNumAtoms() == 2
        results.append(Path(module.__file__).resolve())

    monkeypatch.setattr(command, "measure" if name == "atom_sites" else "evaluate", check)
    monkeypatch.setattr(sys, "argv", [name, str(tmp_path), "--module", chemistry.__file__,
                                      "--output", str(tmp_path / "out.json")])
    command.main()
    assert results == [Path(chemistry.__file__).resolve()]
    assert sys.modules["markush.chemistry"] is chemistry


def test_alignment_comparison_loads_split_baseline(tmp_path, monkeypatch):
    from scripts.diagnostics import alignment_compare as command

    (tmp_path / "panels.json").write_text("[]")
    monkeypatch.setattr(command.ablation, "batches", lambda *args: [dict(
        suite="demo", split="holdout", name="a", file="demo", sha256="test", stereo="none"
    )])
    observed = []

    def measure(batch, module):
        observed.append(module)
        assert module.molecule("CO").GetNumAtoms() == 2
        return dict(formulas=1, fixed=0, verified=1, valid=1)

    monkeypatch.setattr(command, "evaluate", measure)
    monkeypatch.setattr(sys, "argv", ["compare", "--baseline", chemistry.__file__, "--original-66", str(tmp_path),
                                      "--new-panels", str(tmp_path), "--output", str(tmp_path / "result")])
    command.main()
    assert len(observed) == 2 and observed[1] is chemistry
    assert sys.modules["markush.chemistry"] is chemistry


def test_missing_fragment_not_counted_as_a_pass(lab, monkeypatch):
    from markush.substituents.review import fragments
    original = fragments._mapped_source

    def missing(fragment, source, row):
        return row["id"] != "012" and original(fragment, source, row)

    monkeypatch.setattr(fragments, "_mapped_source", missing)
    result = drawing_review.run(*lab[:2], "12")
    assert result["checked_ownership"] == 12
    assert result["pending_ids"] == ["012"]
    assert result["evidence_complete"] == result["passed"] == 11


def test_benchmark_wait_and_reopened_position(lab, monkeypatch):
    from markush.substituents.review import fragments
    original = fragments.saved_index
    calls = []

    def observe(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(fragments, "saved_index", observe)
    result = drawing_review.run(*lab[:2], "12")
    assert len(calls) == 1
    assert [item["status"] for item in result["cut_attempts"]] == [400, 200]
    assert result["seconds"]["cut_preview"] >= result["cut_attempts"][-1]["seconds"]
    assert result["seconds"]["final_check"] > 0 and result["elapsed"] > result["seconds"]["cut_preview"]
    assert result["origins"] == {"按位置批选": 12}
    assert result["passed"] == 12


@pytest.mark.parametrize("kind,origin", [("manual", "人工选择"), ("fragment", "批量应用")])
def test_other_selection_paths(lab, kind, origin):
    result = drawing_review.run(*lab[:2], "12", selection=kind)
    assert result["origins"] == {origin: 12}
    assert result["passed"] == result["rows"] == 12


def test_projection_cache_is_bounded_isolated_and_rechecks_dependencies(monkeypatch):
    from markush.substituents.review import fragments
    calls = []

    def saved(formula, records):
        calls.append(1)
        return dict(groups=[dict(line=records[0]["line"])])

    monkeypatch.setattr(fragments, "saved_index", saved)
    cache = fragments.SavedProjection()
    tenant = ("user", "project", "revision")
    formula = dict(assignments={"001": ["A"]})
    rows = [dict(line=2), dict(line=3)]
    cache.read(tenant, formula, rows)["groups"].clear()
    assert cache.read(tenant, formula, rows) == dict(groups=[dict(line=2)])
    assert len(calls) == 1
    for index in range(3):
        changed = list(tenant)
        changed[index] = "other"
        cache.read(tuple(changed), formula, rows)
        cache.read(tenant, formula, rows)
    assert len(calls) == 7
    formula["assignments"]["001"][0] = "B"
    cache.read(tenant, formula, rows)
    assert cache.read(tenant, formula, rows[::-1])["groups"] == [dict(line=3)]
    assert len(calls) == 9
    fragments.SavedProjection().read(tenant, formula, rows[::-1])
    assert len(calls) == 10


def test_split_baseline_isolated_even_during_lazy_imports_and_failure(tmp_path):
    from scripts.benchmarks.baseline import engine_for
    package = tmp_path / "markush"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "helper.py").write_text("name = 'baseline'")
    baseline = package / "chemistry.py"
    baseline.write_text("from . import helper\ndef late():\n    from markush.helper import name\n    return name")
    with engine_for(baseline) as module:
        assert module.helper.name == module.late() == "baseline"
    assert "markush.helper" not in sys.modules
    assert sys.modules["markush.chemistry"] is chemistry
    single = tmp_path / "historic.py"
    single.write_text("name = 'independent'")
    with engine_for(single) as module:
        assert module.name == "independent"
    single.write_text("import markush.chemistry")
    with pytest.raises(ImportError):
        with engine_for(single):
            pytest.fail("The historic single file borrowed the current package")
    assert sys.modules["markush.chemistry"] is chemistry
