"""Only complete, position-checked layouts can replace a group of fixed structures."""

import pytest
from rdkit import Chem
from rdkit.Chem.Scaffolds import MurckoScaffold
from markush.chemistry import import_csv, molecule
from markush.formulas import design, shared_layout, topology_candidates
from markush.chem.candidates import fixed_candidates, validate_candidates
from markush.chem.term_semantics import CandidateSearchLimit


@pytest.mark.parametrize(
    "error,code", [(ValueError, "calculation_failed"), (CandidateSearchLimit, "search_limited")]
)
def test_failed_topology_is_visible_without_dropping_other_verified_designs(monkeypatch, error, code):
    records = import_csv(b"ID,SMILES\n1,Fc1nccc(C)c1\n2,Fc1nccc(CC)c1\n3,Clc1nccc(C)c1\n")

    def reject(*args, **kwargs):
        raise error("synthetic")

    monkeypatch.setattr(topology_candidates, "_columns", reject)
    result = design.design_formulas(
        records,
        lambda *a, **kw: None,
        time_limit=15,
        deep=False,
        groups=[],
        limits=None,
        previous=None,
        preview=True,
    )
    assert result["status"] == "verified"
    trace = result["search"]
    assert trace["topology"][code] == 3
    assert trace["limited"]
    assert trace.get("calculation_failed", 0) == (3 if error is ValueError else 0)


@pytest.mark.parametrize("status", ["consistent", "incomplete", "review"])
def test_partial_bridge_keeps_original_candidates_and_missing_evidence(monkeypatch, status):
    tails = ["CCC", "CCO", "CCS", "CCN", "CCCC", "CCCO", "CCCS", "CCCN"]
    rows = import_csv(
        ("ID,SMILES\n" + "".join(f"{i},c1ccc2c(c1){tail}2\n" for i, tail in enumerate(tails))).encode(),
        retain_unspecified=True,
    )
    frameworks = {
        r["key"]: Chem.MolToSmiles(MurckoScaffold.GetScaffoldForMol(molecule(r["key"])), isomericSmiles=False)
        for r in rows
    }
    original = shared_layout.fit_explicit_layout

    def fit(*args, **kwargs):
        result = original(*args, **kwargs)
        if result and kwargs.get("keep_bridge") and status != "consistent":
            return result[0], dict(
                result[1],
                status=status,
                unassessed_ids=["0"] if status == "incomplete" else [],
                review_ids=["0"] if status == "review" else [],
            )
        return result

    monkeypatch.setattr(shared_layout, "fit_explicit_layout", fit)
    candidates = shared_layout.compact_verified_layouts(rows, fixed_candidates(rows), frameworks)
    validate_candidates(rows, candidates)
    if status == "consistent":
        assert [c["method"] for c in candidates] == ["aligned_bridge"]
    else:
        assert all(c["method"] == "fixed_structure" for c in candidates)
        (item,) = [c for c in candidates if "0" in c["input_ids"]]
        assert item["alignment_review"]["status"] == status
        assert item["alignment_review"]["ids"] == ["0"]
