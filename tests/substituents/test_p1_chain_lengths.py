"""Length templates cannot select the first of several complete assignments."""
import pytest

from markush.chemistry import (decompose, decompose_chain_length_core, import_csv, normalize_markush_smiles,
                               rebuild)
from markush.stage1_candidates import solve_rows
from markush.stage1_mutations import combo_key


@pytest.mark.parametrize("template,target", [
    ("N[C0-C3]C[C1-C4]O", "NCCCO"),
    ("Fc1ccc([C0-C3]C[C1-C4]c2ccccn2)cc1", "Fc1ccc(CCCc2ccccn2)cc1"),
    ("N[C1-C3]C[*:7]", "NCCCF"),
])
def test_ambiguous_chain_lengths_keep_both_assignments_for_manual_review(template, target):
    rows = import_csv(f"id,SMILES\nA,{target}\nB,{target}\n".encode())
    core = normalize_markush_smiles(template)
    result = decompose(rows, core)
    assert not result["groups"]
    assert {item["id"] for item in result["pending"]} == {"A", "B"}
    auto, pending = solve_rows({"core": core}, rows)
    assert not auto
    for item in result["pending"]:
        assert item["code"] == "ambiguous_chain_length"
        options = pending[item["id"]]["options"]
        assert len(options) == len({combo_key(terms) for terms in options}) == 2
        assert options == item["candidate_groups"]
        assert all(rebuild(core, terms) == rows[0]["key"] for terms in options)


def test_unique_and_ambiguous_chain_lengths_are_isolated_by_identifier():
    rows = import_csv(b"id,SMILES\nA,NCCCO\nB,NCCO\nC,NCF\nD,NCCO\n")
    core = "N[C0-C3]C[C1-C4]O"
    result = decompose(rows, core, selected_ids=["A", "B", "C"])
    group, = result["groups"]
    assert set(group["assignments"]) == {"B"}
    assert rebuild(group["core"], group["assignments"]["B"]) == rows[1]["key"]
    assert {item["id"]: item["code"] for item in result["pending"]} == {
        "A": "ambiguous_chain_length", "C": "template_mismatch"}


@pytest.mark.parametrize("target", ["NCCO", "NCCCO"])
def test_a_prefix_match_is_not_proof_of_uniqueness(target):
    rows = import_csv(f"id,SMILES\nA,{target}\n".encode())
    # The first two allocations give NCCO and NCCCO. Neither may be adopted
    # until the other allocations are checked.
    result = decompose_chain_length_core(rows, "N[C0-C3]C[C1-C4]O", max_trials=2)
    assert not result["groups"]
    pending, = result["pending"]
    assert pending["code"] == "search_limited" and pending["candidates_truncated"]
    assert not pending.get("candidate_groups")
