"""Synthetic, in-memory topology proposals and independent whole-draft checks."""
from itertools import product
from time import monotonic

import pytest

from markush import ai_preview, assignment_trace, topology_candidates as topo
from markush.chemistry import chain_length_sites, import_csv, molecule
from markush.contracts import Revision
from markush.total_formula import checked_total_candidate, same_formula
from markush.work import calculate


def _records(smiles):
    csv = "id,SMILES\n" + "\n".join(f"T{i},{s}" for i, s in enumerate(smiles))
    rows = import_csv(csv.encode())
    assert not any(row["problems"] for row in rows)
    return rows


def _series(values, k=4):
    return [x + "c1ccc(C(=O)N2" + "C" * k + y + "C" * n + "2)cc1"
            for (y, n), x in product(values, ("F", "Cl", "Br"))]


def _search(rows, *, deep=False, trace=None):
    return list(topo.discover_topologies(rows, deadline=monotonic() + 10, deep=deep, trace=trace))


def _check(smiles, kind, *, deep=False, status="consistent"):
    records = _records(smiles)
    matches = [(g, a) for k, g, a in _search(records, deep=deep) if k == kind]
    assert matches
    group, alignment = matches[0]
    assert alignment["status"] == status
    ids = {r["id"] for r in records}
    assert set(group["assignments"]) == ids
    candidate = checked_total_candidate(records, group, alignment)
    assert candidate["check"] == {"verified": len(records), "missing": 0, "extra": 0, "stereo_warnings": 0}
    assert same_formula(group, candidate["group"])
    rules = Revision(batch_id="synthetic", stage=1, title="test", groups=[group]).model_dump()
    report = calculate(records, rules, [], lambda *args, **kwargs: None)
    assert set(report["verified_ids"]) == ids
    scope = report["draft_scope"]
    assert scope["complete"] and set(scope["covered_ids"]) == ids and scope["extra_count"] == 0
    if status == "consistent":
        assert report["validation"]["status"] == "verified"
        assert not alignment["review_ids"] and not alignment["unassessed_ids"]
    else:
        assert report["validation"]["status"] == "needs_correction"
        assert any(item["code"] == "mapping_ambiguous" for item in report["validation"]["issues"])
    return group, alignment


@pytest.mark.parametrize(("k", "values"), [(4, "ON"), (6, "ON"), (6, "CNOS")])
def test_saturated_ring_atom_preserves_ring_and_observed_domain(k, values):
    group, _ = _check(_series(((y, 6) for y in values), k), "ring_atom")
    assert group["atom_choices"] == {"X1": sorted(values)}
    assert max(map(len, molecule(group["core"]).GetRingInfo().AtomRings())) == k + 8


def test_two_distinct_x_positions_and_symmetric_rejection():
    def series(left):
        return ["Fc1ccc(C(=O)N2" + left + a + "CC" + b + "CCC2)cc1"
                for a, b in product("NO", repeat=2)]

    group, _ = _check(series("CCCC"), "ring_atom")
    assert group["atom_choices"] == {"X1": ["N", "O"], "X2": ["N", "O"]}
    # NO and ON become interchangeable when the two sides are equally long.
    trace = {}
    assert not _search(_records(series("CCC")), trace=trace)
    assert trace["ambiguous_assignment"] >= 1


def test_fused_spiro_and_large_ring_closures_survive():
    fused, _ = _check(["Fc1ccc2c(c1)CC" + y + "CCC2" for y in "NO"], "ring_atom")
    spiro, _ = _check(["N2CCC3(CCCCC3)CC" + y + "CC2" for y in "NO"], "ring_atom", status="review")
    for group in (fused, spiro):
        assert molecule(group["core"]).GetRingInfo().NumRings() == 2
    large, _ = _check(_series([("O", 16)], 6), "ring_substituent")
    assert max(map(len, molecule(large["core"]).GetRingInfo().AtomRings())) == 24


def test_aryl_hydrogen_and_vacancy_are_distinct():
    group, _ = _check([x + "c1cc" + y + "cc1C#N" for x, y in product(("F", "Cl"), "cn")], "ring_atom")
    assert group["atom_choices"] == {"X1": ["CH", "N"]}
    changed, _ = _check(["Fc1cc" + y + "cc1C#N" for y in ("n", "c", "c(F)", "c(Br)")], "ring_atom")
    assert changed["atom_choices"] == {"X1": ["C", "N"]}
    assert "[*:1]" in changed["assignments"]["T0"]
    assert "[H][*:1]" in changed["assignments"]["T1"]


def test_conserved_stereochemistry_only():
    smiles = [x + "c1ccc(C(=O)N2CC[C@H](C)CCC" + y + "CCCCCC2)cc1"
              for x, y in product(("F", "Cl"), "NO")]
    group, _ = _check(smiles, "ring_atom")
    assert "@" in group["core"]
    smiles[0] = smiles[0].replace("@", "@@")
    assert not _search(_records(smiles), deep=True)


@pytest.mark.parametrize(("k", "lengths"), [(4, (6, 7, 8)), (9, (0, 1, 2))])
def test_single_chain_in_ring_including_zero(k, lengths):
    group, _ = _check(_series((("O", n) for n in lengths), k), "ring_length")
    assert list(chain_length_sites(molecule(group["core"])).values()) == [(min(lengths), max(lengths), 2)]


def test_symmetric_chain_not_certified_from_round_trip_alone():
    rows = _series([("O", 6), ("O", 7), ("O", 8)], 6)
    _, alignment = _check(rows, "ring_length", status="review")
    assert set(alignment["review_ids"]) == {"T0", "T1", "T2"}


def test_mixed_ring_and_recovering_a_carbon_hidden_in_a_chain():
    group, _ = _check(_series(product("ON", (6, 7))), "ring_mixed")
    assert "C6-C7" in group["core"] and group["atom_choices"] == {"X1": ["N", "O"]}
    group, alignment = _check(_series(product("CNOS", (6, 7))), "ring_mixed", deep=True, status="review")
    assert "C6-C7" in group["core"] and group["atom_choices"] == {"X1": list("CNOS")}
    assert set(alignment["review_ids"]) == {f"T{i}" for i in range(6)}


def test_single_anchor_and_two_varying_paths():
    group, _ = _check(_series([("C", 6), ("C", 7)]), "ring_length")
    assert molecule(group["core"]).GetRingInfo().NumRings() == 2
    data = ["COC(=O)N1" + "C" * k + y + "C" * n + "1" for k, y, n in product((3, 4), "NO", (6, 7))]
    group, _ = _check(data, "ring_mixed")
    assert set(chain_length_sites(molecule(group["core"])).values()) == {(3, 4, 2), (6, 7, 2)}


def test_sparse_or_duplicate_ranges_use_distinct_explicit_linkers():
    sparse, _ = _check(_series([("O", 6), ("O", 8)]), "linker")
    assert "L1" in sparse["core"] and "C6-C8" not in sparse["core"]
    double = ["COc1cc(C(=O)N2" + "C" * k + "OCN" + "C" * n + "2)cc(F)c1"
              for k, n in product((3, 4), repeat=2)]
    group, _ = _check(double, "linker")
    assert "L1" in group["core"] and "L2" in group["core"]


@pytest.mark.parametrize(("values", "kind"), [
    (("", "C", "CC"), "linker_length"), (("", "N", "O"), "linker"), (("C", "N", "O"), "linker_atom"),
    (("NC(=O)", "C(=O)N"), "linker"), (("", "O", "C(=O)N", "S(=O)(=O)N"), "linker")])
def test_inter_ring_linker(values, kind):
    data = [x + "c1ccc(" + y + "c2ccncc2)cc1" for x, y in product(("F", "Cl"), values)]
    group, _ = _check(data, kind)
    assert molecule(group["core"]).GetRingInfo().NumRings() == 2
    assert len(_search(_records(data))) == 1


def test_deep_search_for_nonconserved_peripheral_ring():
    data = [x + "N2CCCCCC" + y + "CCCCCC2" for x, y in product(("c1ccccc1", "CC"), "NO")]
    assert not _search(_records(data))
    group, _ = _check(data, "ring_atom", deep=True)
    assert max(map(len, molecule(group["core"]).GetRingInfo().AtomRings())) == 14


def test_permutation_and_duplicate_structures_preserve_every_id():
    data = _series([("N", 6), ("O", 6)])
    records = _records([*data, data[0]])
    out = _search(records)
    assert out and out == _search(records[::-1])
    _, group, alignment = out[0]
    assert set(group["assignments"]) == {r["id"] for r in records}
    assert group["assignments"]["T0"] == group["assignments"]["T6"]
    assert group["assignments"]["T0"] is not group["assignments"]["T6"]
    assert alignment["reference_id"] in group["assignments"]
    assert not _search([*records, records[0]])
    records[-1]["problems"].append("unspecified_stereo")
    assert not _search(records)


def test_partial_search_never_yields_partial_group(monkeypatch):
    records = _records(_series([("N", 6), ("O", 6)]))
    trace = {}
    assert not list(topo.discover_topologies(records, deadline=0, trace=trace))
    assert trace == {"timeout": 1}
    monkeypatch.setattr(topo, "solve_rows", lambda g, rs: ({}, {rs[0]["id"]: {"code": "search_limited"}}))
    assert not _search(records, trace=trace)
    assert trace["search_limited"] == 1
    signal = ai_preview.Preview()
    with ai_preview.bind(signal):
        signal.stopped.set()
        with pytest.raises(ai_preview.PreviewCancelled):
            _search(records)


def test_unassessed_position_is_explicit(monkeypatch):
    records = _records(_series([("N", 6), ("O", 6)]))
    monkeypatch.setattr(assignment_trace, "MAX_ALIGNMENTS", 1)
    trace = {}
    (_, _, alignment), = _search(records, trace=trace)
    assert alignment["status"] == "incomplete" and trace["match_limit"] == len(records)
    assert set(alignment["unassessed_ids"]) == {r["id"] for r in records}


def test_bond_order_parity_at_two_fully_substituted_centres():
    data = ["Fc1ccc(C(=O)N2CC[C@](C)(F)" + "C" * n + "[C@](O)(Cl)CC2)cc1" for n in (4, 5)]
    group, _ = _check(data, "ring_length")
    assert group["core"].count("[C@") == 2
    data[0] = data[0].replace("[C@](O)", "[C@@](O)")
    assert not _search(_records(data))


@pytest.mark.parametrize("units", [
    ("CC", "C#C"), ("C", "[13CH2]"), ("N", "[NH2+]"), ("/C=C/", "/C=C\\"),
])
def test_protected_ring_features_are_not_collapsed_to_an_x_or_repeat(units):
    data = ["Fc1ccc(C(=O)N2CCCC" + unit + "CCCCCC2)cc1" for unit in units]
    assert not _search(_records(data), deep=True)


def test_oversized_molecule_and_many_sites_fail_closed(monkeypatch):
    rows = _records(["C" * 251 + "c1ccc(" + x + ")cc1" for x in ("F", "Cl")])
    trace = {}
    assert not _search(rows, trace=trace)
    assert trace == {"atom_limit": 1}
    monkeypatch.setattr(topo, "MAX_SITES", 1)
    assert not _search(_records(_series([("O", 6), ("O", 7)])), trace=trace)
    assert trace["site_limit"] == 1


def test_directional_linkers_require_a_separate_claim_scope_check():
    records = _records(["Fc1ccc(" + unit + "c2ccncc2)cc1" for unit in ("CN", "NC")])
    checks = {}
    for kind, group, alignment in _search(records):
        assert checked_total_candidate(records, group, alignment)["check"]["extra"] == 0
        rules = Revision(batch_id="synthetic", stage=1, title="test", groups=[group]).model_dump()
        scope = calculate(records, rules, [], lambda *args, **kwargs: None)["draft_scope"]
        assert scope["complete"]
        checks[kind, "L2" in group["core"]] = scope["extra_count"]
    # Independent X values also allow CC and NN. A single oriented L1
    # preserves the correlation, permitting only CN and NC.
    assert checks["linker_atom", False] == 2
    assert checks["linker", False] == 0
