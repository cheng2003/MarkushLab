"""An X substitution can release a map number reserved in the drawn formula."""
import pytest

from markush.chemistry import import_csv, molecule, normalize_markush_smiles, rebuild
from markush.contracts import DrawingPreview
from markush.core_edit import _split_bucket
from markush.stage1_candidates import solve_rows
from markush.stage1_drawing import catalog, make_plan
from markush.stage1_mutations import combo_key


def formula(tail):
    return dict(core=normalize_markush_smiles(f"C(=[O:1])(N{tail})c1cnccc1"),
                x_sites=1, atom_choices={"X1": ["O", "S"]})


def ports(parts):
    return {site: {a.GetAtomMapNum() for a in molecule(value).GetAtoms() if not a.GetAtomicNum()}
            for site, value in (p.split("=") for p in parts if p.startswith("R"))}


@pytest.mark.parametrize("first", [1, 9])
def test_concrete_x_returns_original_ports_for_draw_and_edit(first):
    # R1 reserves map 1 even without X1. R9 exercises a real 1 -> 2 remap.
    group = formula(f"[*:{first}][*:4]")
    records = import_csv(b"id,SMILES\nA,CCNC(=O)c1cnccc1\nB,NONC(=S)c1cnccc1\n")
    trial = catalog(dict(formula=group, records=records, protected=[], history={}))
    assert trial["auto_ids"] == ["A", "B"] and not trial["pending"]
    preview = make_plan("test", None, records, None, {}, trial, DrawingPreview(job_id="test", expected_head=None))
    assert set(preview["outcome"]["verified_ids"]) == {"A", "B"}
    for record, symbol, inner, outer in zip(records, ("O", "S"), ("C", "O"), ("C", "N"), strict=True):
        parts = trial["auto"][record["id"]]
        assert combo_key(parts) == combo_key([f"X1={symbol}", f"R{first}=[*:{first}]{inner}[*:2]", f"R4={outer}[*:2]"])
        solved, errors = {}, {}
        _split_bucket(group, [record], [f"X1={symbol}"], set(), solved, errors)
        assert not errors and solved == {record["id"]: parts}


def test_chain_port_renumbering_is_simultaneous_and_manual_options_use_the_same_drawing():
    group = formula("[*:9][*:4][*:7]")
    records = import_csv(b"id,SMILES\nA,CCCNC(=O)c1cnccc1\nB,CCNC(=O)c1cnccc1\n")
    auto, pending = solve_rows(group, records)
    assert set(auto) == {"A"} and len(pending["B"]["options"]) == 4
    solved, errors = {}, {}
    _split_bucket(group, records, ["X1=O"], set(), solved, errors)
    assert solved == auto and errors["B"]["candidate_groups"] == pending["B"]["options"]
    for key, terms in [("A", auto["A"]), *(("B", p) for p in pending["B"]["options"])]:
        assert ports(terms) == {"R9": {9, 2}, "R4": {2, 3}, "R7": {3}}
        assert rebuild(group["core"], terms, x_sites=1, atom_choices=group["atom_choices"]) == next(
            row["key"] for row in records if row["id"] == key)


def test_branched_variable_graph_keeps_each_edge_on_its_named_r_sites():
    group = formula("[*:9]([*:4])[*:7]")
    records = import_csv(b"id,SMILES\nA,CCNC(=O)c1cnccc1\n")
    auto, pending = solve_rows(group, records)
    assert not pending
    assert ports(auto["A"]) == {"R9": {9, 2, 3}, "R4": {2}, "R7": {3}}
    assert rebuild(group["core"], auto["A"], x_sites=1, atom_choices=group["atom_choices"]) == records[0]["key"]
