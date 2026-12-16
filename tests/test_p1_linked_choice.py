"""No automatic choice between alternate verified linked-R assignments."""
from copy import deepcopy
from xml.etree import ElementTree

import pytest

from markush.chemdraw import cdxml
from markush.chemistry import decompose, import_csv, molecule, rebuild, split_linked_r_values
from markush.contracts import Revision
from markush.export import stage1_claim_body, stage1_draft
from markush.linked_r_batch import (apply_position_split, auto_split_linked_r, chain_split_plan,
                                    linked_r_chain)
from markush.work import calculate


CORE = "N#Cc1cc(Cl)cc({})c1"


def problem(sites, tails):
    data = "id,SMILES\n" + "".join(f"{k},{CORE.format(tail)}\n" for k, tail in tails.items())
    rows = import_csv(data.encode())
    assert not any(row["problems"] for row in rows)
    base = decompose(rows, CORE.format("[*:17]"))
    assert not base["pending"]
    group, = base["groups"]
    core = CORE.format("".join(f"[*:{n}]" for n in sites))
    return rows, {**group, "core": core}, linked_r_chain(molecule(core))


@pytest.mark.parametrize("tail", ["CO", "CN", "[13CH2]O"])
def test_terminal_hydrogen_is_not_unique_when_a_middle_site_can_be_omitted(tail):
    rows, group, edges = problem((17, 26, 32), {"A": tail, "B": tail})
    original = deepcopy(group)
    plan = chain_split_plan(group, rows, edges)
    assert not plan["assignments"]
    pending, = plan["pending_groups"]
    assert set(pending["ids"]) == {"A", "B"}
    hydrogen, = pending["cuts"]
    assert hydrogen[-1].startswith("[H]")
    direct = pending["optional_bond_cuts"]
    assert any("-" in cut[1] and "-" not in cut[0] for cut in direct)
    for cut in (hydrogen, *direct):
        chosen = chain_split_plan(group, rows, edges, review_cut=cut)
        assert not chosen["pending_groups"]
        for row in rows:
            parts = chosen["assignments"][row["id"]]
            assert rebuild(group["core"], parts) == row["key"]
            values, _ = split_linked_r_values(parts)
            assert tuple(values[site] for site in pending["sites"]) == cut
    assert group == original


@pytest.mark.parametrize("reference,expected", [("CNO", "direct"), ("CON", "hydrogen"), ("SCF", "pending")])
def test_only_a_matching_complete_reference_can_break_the_tie(reference, expected):
    rows, group, edges = problem((17, 26, 32), {"short": "CO", "full": reference})
    plan = chain_split_plan(group, rows, edges)
    assert "full" in plan["assignments"]
    if expected == "pending":
        assert "short" not in plan["assignments"]
        assert plan["pending_groups"][0]["ids"] == ["short"]
    else:
        assert not plan["pending_groups"]
        values, _ = split_linked_r_values(plan["assignments"]["short"])
        assert ("-" in values["R26"]) == (expected == "direct")
        assert values["R32"].startswith("[H]") == (expected == "hydrogen")


@pytest.mark.parametrize("reverse", [False, True])
def test_edit_and_initial_drawing_leave_ring_direction_to_the_user(reverse):
    pairs = [("A", "Nc2ccccc2C"), ("B", "Nc2ccccc2F"), ("C", "OC")]
    rows, group, edges = problem((17, 32), dict(reversed(pairs) if reverse else pairs))
    # A former ordinary far-site term must not remain after moving it onto R17.
    legacy = {**group, "assignments": {k: parts + ["[H][*:32]"] for k, parts in group["assignments"].items()}}
    automatic = auto_split_linked_r(legacy, rows)
    plan = chain_split_plan(group, rows, edges)
    assert plan["assignments"].keys() == {"C"}
    assert automatic["C"] == plan["assignments"]["C"]
    assert {k for entry in plan["pending_groups"] for k in entry["ids"]} == {"A", "B"}
    assert all(len(entry["cuts"]) == 2 for entry in plan["pending_groups"])
    for key in ("A", "B"):
        assert automatic[key] == group["assignments"][key]
    choices = [apply_position_split(group, rows, mode)["assignments"]
               for mode in ("after_unit_1", "after_first_ring")]
    for row in rows:
        key = row["id"]
        if key in {"A", "B"}:
            assert choices[0][key] != choices[1][key]
            assert all(rebuild(group["core"], selected[key]) == row["key"] for selected in choices)
    assert auto_split_linked_r({**group, "assignments": choices[0]}, rows) == choices[0]


@pytest.mark.parametrize("mass", [2, 3])
def test_explicit_hydrogen_isotope_keeps_its_terminal_atom_in_trace_and_claim(mass):
    rows, group, edges = problem((17, 26, 32), {"A": f"NC[{mass}H]"})
    plan = chain_split_plan(group, rows, edges)
    assert not plan["pending_groups"]
    label = f"[{mass}H][*:{edges[-1].join}]"
    values, _ = split_linked_r_values(plan["assignments"]["A"])
    assert values["R32"] == label
    group["assignments"] = plan["assignments"]
    rules = Revision(batch_id="test", stage=1, title="同位素", groups=[group]).model_dump()
    result = calculate(rows, rules, [], lambda _: None)
    assert result["validation"]["status"] == "verified"
    terms = result["validation"]["rows"][0]["assignments"][0]["terms"]
    last, = (t for t in terms if t["slots"] == ["R32"])
    assert last["kind"] == "fragment" and last["alignment"] == "unique"
    index, = last["atom_indices"]
    assert molecule(rows[0]["raw"]).GetAtomWithIdx(index).GetIsotope() == mass
    content = stage1_claim_body(rules, stage1_draft(rules), include_scope=True)
    assert content["text_audit"]["ok"]
    figure, = content["fragments"]
    assert figure["smiles"] == label
    drawing = ElementTree.fromstring(cdxml(molecule(label), substituent=True))
    assert drawing.find(f".//n[@Element='1'][@Isotope='{mass}']") is not None


@pytest.mark.parametrize("tail", ["N[C@@H]([2H])F", "N[C@H]([2H])[3H]", "N[C@](F)([2H])Cl"])
def test_isotope_does_not_override_a_competing_explicit_cut(tail):
    rows, group, edges = problem((17, 26, 32), {"A": tail})
    plan = chain_split_plan(group, rows, edges)
    assert not plan["assignments"]
    pending, = plan["pending_groups"]
    assert len(pending["cuts"]) >= 2
    assert any(cut[-1].startswith("[2H]") for cut in pending["cuts"])
    for cut in pending["cuts"]:
        selected = chain_split_plan(group, rows, edges, review_cut=cut)
        assert rebuild(group["core"], selected["assignments"]["A"]) == rows[0]["key"]


def test_one_atom_position_strategy_never_swaps_deuterium_for_added_h():
    rows, group, _ = problem((17, 32), {"D": "C[2H]", "H": "C", "both": "[C@H]([2H])[3H]"})
    automatic = auto_split_linked_r(group, rows)
    selected = apply_position_split(group, rows, "two_unit_exact")
    assert set(selected["assignments"]) == {"H", "D"}
    assert automatic["both"] == group["assignments"]["both"]
    for key, label in (("H", "[H]"), ("D", "[2H]")):
        values, _ = split_linked_r_values(automatic[key])
        assert values["R32"].startswith(label)
        assert automatic[key] == selected["assignments"][key]
