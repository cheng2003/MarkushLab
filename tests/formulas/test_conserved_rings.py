"""A variable pendant ring must not erase the shared scaffold of a series."""

from itertools import product
from time import monotonic

import pytest

from markush.chemistry import import_csv, molecule
from markush.formulas import topology_candidates as topology
from markush.formulas.designs.runs import ALGORITHM, identities
from markush.formulas.total_formula import ALIGNMENT_VERSION, checked_total_candidate


def rows_for(texts):
    csv = "ID,SMILES\n" + "".join(f"ID{i},{s}\n" for i, s in enumerate(texts))
    rows = import_csv(csv.encode(), retain_unspecified=True)
    assert all(not r["problems"] for r in rows)
    return rows


def family():
    # The fused system survives changes in ring size, in heteroatom type
    # and in a side chain that can itself carry a ring.
    return rows_for(
        f"O=C1NCC{a}CCOc2cc({b})cc(c2)C{'C' * n}1"
        for a, b, n in product("CO", ["F", "Cl", "CC3CC3", "NC3CCCC3"], [1, 2])
    )


def search(rows, deep=False):
    return list(
        topology.discover_topologies(rows, deadline=monotonic() + 25, deep=deep, include_conserved=True)
    )


def ring_count(group):
    mol = molecule(group["core"])
    return mol.GetRingInfo().NumRings()


@pytest.mark.parametrize("deep", [False, True])
def test_conserved_ring_expansion_keeps_both_ends_and_a_variable_length(deep):
    rows = rows_for(
        f"O=C1N(c2ccc({end})cc2)CCC{x}C{'C' * n}CC1"
        for end, x, n in product(["F", "OCC3CC3", "NC3CCCCC3"], "NO", [1, 2])
    )
    designs = search(rows, deep)
    both = [(group, alignment) for _, group, alignment in designs if ring_count(group) >= 2]
    assert both
    group, alignment = both[0]
    assert "C4-C5" in group["core"] and sorted(group["atom_choices"].values()) == [["N", "O"]]
    assert checked_total_candidate(rows, group, alignment)["check"]["verified"] == len(rows)
    assert group in [g for _, g, _ in search(rows[::-1], deep)]


def test_optional_ring_with_implicit_methylene_does_not_force_a_small_ring():
    rows = family()
    designs = search(rows)
    assert any(
        "C1-C2" in g["core"] or "C2-C3" in g["core"]
        for kind, g, _ in designs
        if kind == "ring_mixed" and g["atom_choices"] == {"X1": ["C", "O"]}
    )


def test_shared_spiro_and_stereocentre_with_optional_pendant_rings():
    rows = rows_for(f"O=C1NCC2(CCC2)CC[C@H](F)CN1CCc1cc({s})ccc1" for s in ("Br", "CO", "C3CC3", "OC3CCCC3"))
    choices = search(rows)
    assert any(
        ring_count(g) == 3
        and "@" in g["core"]
        and checked_total_candidate(rows, g, a)["check"]["verified"] == len(rows)
        for _, g, a in choices
    )


def test_changed_stereo_is_not_assigned_to_a_fixed_hand():
    rows = rows_for(["O=C1NC[C@H](F)CCc2cc(Cl)ccc2CC1", "O=C1NC[C@@H](F)CCc2cc(C3CC3)ccc2CC1"])
    assert not search(rows)


def test_previous_ranking_and_search_results_cannot_resume_as_current():
    runs = identities("batch", family())
    versions = {spec["algorithm"] for slot, spec in runs.values() if slot == "single"}
    assert 11 in versions and ALGORITHM > 11
    assert ALIGNMENT_VERSION > 13


@pytest.mark.parametrize("missing", [False, True])
def test_one_confirmed_larger_drawing_survives_the_soft_deadline(monkeypatch, missing):
    from markush.formulas.designs import comparison

    rows = rows_for(["Fc1cc(Cl)ccc1CCO", "Fc1cc(Br)ccc1CCO"])
    rich = {"core": "Fc1cc([*:1])ccc1CCO"}
    summary, terms, _ = comparison.evaluate(rich, rows)
    assert len(summary["matched"]) == 2
    if missing:
        terms.pop("ID1")
    rich["assignments"] = terms
    clock = [0]

    def candidates(*args, **kwargs):
        clock[0] += 300
        return dict(
            group=dict(core="OCC[*:1]"),
            designs=[dict(groups=[rich], alignment=dict(status="consistent"))],
        )

    monkeypatch.setattr(comparison, "monotonic", lambda: clock[0])
    monkeypatch.setattr(comparison, "propose_total_formula", candidates)
    monkeypatch.setattr(comparison, "experiment", lambda *a, **k: dict(limited=False, proposals=[]))
    result = comparison.compare_designs(rows, [], lambda *a: None, goal="single")
    top = result["options"][0]
    assert top["group"]["core"] == ("OCC[*:1]" if missing else rich["core"])
    assert result["limited"]
    assert len(top["matched"]) == 2


@pytest.mark.parametrize("cost, complete", [(6.5, True), (12.1, False)])
def test_only_finish_a_started_topology_within_the_preview_budget(monkeypatch, cost, complete):
    from markush.formulas import design

    clock = [0]
    validate = topology._validate
    visits = []

    def slow_validation(*args, **kwargs):
        visits.append(clock[0])
        clock[0] += cost
        return validate(*args, **kwargs)

    monkeypatch.setattr(topology, "monotonic", lambda: clock[0])
    monkeypatch.setattr(design, "monotonic", lambda: clock[0])
    monkeypatch.setattr(topology, "_validate", slow_validation)
    monkeypatch.setattr(design, "search_templates", lambda *a, **kw: {"status": "search_limited"})
    monkeypatch.setattr("markush.formulas.ring_recovery.recover_core", lambda *a, **kw: None)
    rows = family()
    result = design.design_formulas(
        rows,
        lambda *a, **k: None,
        time_limit=12,
        deep=False,
        groups=[],
        limits=None,
        previous=None,
        preview=True,
    )
    assert visits == [0]
    assert result["search"]["limited"] and result["search"]["topology"]["timeout"]
    assert bool(result.get("group")) == complete
    if complete:
        assert result["check"]["verified"] == len(rows)
        assert result["alignment"]["status"] == "consistent"


def test_enumerating_methylene_positions_does_not_reparse_every_side_chain(monkeypatch):
    original = topology._branches
    calls = []

    def count(mol, *args):
        calls.append(mol)
        return original(mol, *args)

    rows = family()
    mols = [molecule(r["key"]) for r in rows]
    frame = topology.conserved_backbone(mols, lambda: None)
    assert frame
    monkeypatch.setattr(topology, "_branches", count)
    cols = topology._columns(mols, "length", False, 128, monotonic() + 8, expose=True, retained=frame)
    assert cols
    assert len(calls) == len(mols)


@pytest.mark.parametrize("elapsed, cpu, complete", [(13, 7, True), (13, 10, False), (24, 3, False)])
def test_inflight_preview_survives_preemption_but_not_compute_or_wall_exhaustion(
    monkeypatch, elapsed, cpu, complete
):
    from markush.formulas import design

    # The first complete block is a prerequisite for any scheduling credit.
    clock = [0.0, 0.0]
    original = topology.solve_rows
    visits = []

    def measured(*args, **kwargs):
        visits.append(clock[0])
        answer = original(*args, **kwargs)
        clock[:] = [elapsed, cpu]
        return answer

    monkeypatch.setattr(topology, "monotonic", lambda: clock[0])
    monkeypatch.setattr(topology, "thread_time", lambda: clock[1], raising=False)
    monkeypatch.setattr(design, "monotonic", lambda: clock[0])
    monkeypatch.setattr(topology, "solve_rows", measured)
    monkeypatch.setattr(design, "search_templates", lambda *a, **kw: {"status": "search_limited"})
    monkeypatch.setattr("markush.formulas.ring_recovery.recover_core", lambda *a, **kw: None)
    rows = family()
    result = design.design_formulas(
        rows, lambda *a, **k: None, time_limit=12, deep=False, groups=[],
        limits=None, previous=None, preview=True,
    )
    assert visits == [0]
    assert result["search"]["limited"] and result["search"]["topology"]["timeout"]
    assert bool(result.get("group")) == complete
    if complete:
        assert result["check"]["verified"] == len(rows)
        assert result["alignment"]["status"] == "consistent"
        assert result["search"]["topology"]["scheduling_credit"] == 1
