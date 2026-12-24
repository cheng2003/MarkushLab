"""Check the written search space independently of the example display cap."""
from copy import deepcopy
from itertools import product

import pytest

from markush import stage1_scope
from markush.chain_advisor import _lower_priority, _rank
from markush.chemistry import import_csv, rebuild
from markush.scope_combinations import CombinationSpace
from markush.stage1_changes import summarize_change
from markush.stage1_scope import audit_stage1_scope
from markush.stage1_validation import clean_stage1
from tests.support.stage1_clause_audit import DATA, paired, paragraphs, render, word
from tests.support.stage1_integrity import inputs


def diagonal(count=3, *, child=False, limited=False):
    rules = paired(*([("base", None)] if child else []), write=limited)
    group, = rules["groups"]
    pairs = {str(i): [atom+"[*:1]", "C"*i+"[*:2]"]
             for i, atom in enumerate(["Cl", "Br", "I", "F", "N"][:count], 1)}
    group["assignments"] = pairs
    records = import_csv(inputs(group["core"], pairs))
    result, content = render(rules, records)
    return rules, records, result, content


def run_budget(case, limit):
    rules, records, result, content = case
    return audit_stage1_scope(records, rules, result["generated_smiles"], content=content,
                              claim_ranges=result["claim_ranges"], limit=limit)


def test_all_nine_checked_for_both_claims_distinct_products_counted_once():
    rules, records, result, _ = diagonal(child=True)
    scope = result["draft_scope"]
    assert result["validation"]["status"] == "expanded" and not clean_stage1(result)
    assert scope["complete"] and not scope["work_limited"] and scope["checked_combinations"] == 18
    assert scope["extra_count"] == 6 and len(scope["extra_examples"]) == 3
    assert scope["examples_limited"] and scope["matrix_examples"] is None
    assert all(e["claim_ids"] == ["base", "2"] for e in scope["extra_examples"])
    first, second = scope["claim_checks"]
    assert first["extra_digest"] == second["extra_digest"]
    text = paragraphs(word(rules, result))
    for i, item in enumerate((first, second), 1):
        assert item["candidate_combinations"] == item["checked_combinations"] == 9
        assert item["extra_count"] == 6 and item["matched_count"] == len(records)
        assert f"权利要求 {i} 已发现 6 个额外结构。" in text
        assert any(f"权利要求 {i} 已核对 9 / 9 组取值。" in p for p in text)
    assert "成文范围尚未核完。" not in text and "待核对稿" in text


def test_every_extra_matrix_cell_has_a_reconstructable_witness():
    rules, records, result, _ = diagonal()
    scope = result["draft_scope"]
    group, = rules["groups"]
    columns = zip(*group["assignments"].values(), strict=True)
    expected = {rebuild(group["core"], row) for row in product(*columns)} - {r["key"] for r in records}
    assert len(scope["matrix_examples"]) == len(expected) == 6
    assert {entry["smiles"] for entry in scope["matrix_examples"]} == expected
    for entry in scope["matrix_examples"]:
        assert rebuild(group["core"], entry["fragments"]) == entry["smiles"]
    limited = diagonal(limited=True)
    scope = run_budget(limited, 3)
    assert clean_stage1(limited[2]) and scope["complete"] and not scope["extra_count"]
    assert scope["checked_combinations"] == scope["claim_checks"][0]["candidate_combinations"] == 3


def test_an_unshown_change_is_still_a_save_risk():
    rules, records, result, _ = diagonal()
    stable = summarize_change(rules, rules, result, result, len(records))
    assert not stable["requires_confirmation"]
    reordered = deepcopy(result)
    reordered["draft_scope"]["extra_examples"] = result["draft_scope"]["matrix_examples"][3:]
    assert not summarize_change(rules, rules, result, reordered, len(records))["requires_confirmation"]
    prior = deepcopy(result)
    prior["draft_scope"]["claim_checks"][0]["extra_digest"] = "different_unshown_structure"
    changed = summarize_change(rules, rules, prior, result, len(records))
    assert changed["requires_confirmation"] and changed["extra_count"] == 6
    assert any("权利要求 1 的额外结构" in r for r in changed["risks"])


def test_no_structure_is_declared_extra_on_the_basis_of_a_truncated_target_list():
    rules, records, result, content = diagonal()
    claim, = result["claim_ranges"]
    partial = dict(claim, structures=claim["structures"][:1], listing_truncated=True)
    scope = audit_stage1_scope(records, rules, result["generated_smiles"], claim_ranges=[partial], content=content)
    assert not scope["complete"] and "结构清单尚未核全" in str(scope["review"])
    assert scope["extra_count"] == 0 and not scope["extra_examples"]
    assert scope["claim_checks"][0]["matched_count"] == 1


def test_precise_limit_boundary_and_both_claims_get_a_turn():
    assert run_budget(diagonal(2), 4)["complete"]
    partial = run_budget(diagonal(child=True), 8)
    assert partial["stop_reasons"] == ["budget"] and not partial["complete"]
    assert [c["checked_combinations"] for c in partial["claim_checks"]] == [4, 4]
    assert all(c["candidate_combinations"]==9 and c["stop_notes"] for c in partial["claim_checks"])


def test_large_space_labels_probe_as_lower_bound_in_word(monkeypatch):
    case = diagonal(5)
    rules, records, result, _ = case
    monkeypatch.setattr(stage1_scope, "LARGE_DOMAIN_PROBES", 4)
    scope = run_budget(case, 20)
    check, = scope["claim_checks"]
    assert check["candidate_combinations"] == 25 and check["checked_combinations"] == 9
    assert scope["stop_reasons"] == ["sample"] and scope["extra_count"] == 4
    assert not scope["complete"] and scope["covered_ids"] == [r["id"] for r in records]
    result["draft_scope"] = scope
    text = paragraphs(word(rules, result))
    assert "权利要求 1 已发现至少 4 个额外结构。" in text
    assert "成文范围尚未核完。" in text and check["stop_notes"][0] in text


def test_timeout_keeps_unvisited_inputs_unverified(monkeypatch):
    case = diagonal()
    monkeypatch.setattr(stage1_scope, "SCOPE_SECONDS", 0)
    scope = run_budget(case, 9)
    assert scope["stop_reasons"] == ["timeout"] and not scope["complete"]
    assert not scope["missing_ids"] and len(scope["unverified_ids"]) == 3


def test_explicitly_listed_but_impossible_bond_requires_review():
    rules = paired(write=True)
    result, content = render(rules)
    definition, = content["scope_definitions"]
    definition["terms"] = [*definition["terms"], "N=[*:1]"]
    definition["combination_limits"] = [["N=[*:1]", "C[*:2]"]]
    scope = audit_stage1_scope(import_csv(DATA), rules, result["generated_smiles"], content=content,
                               claim_ranges=result["claim_ranges"])
    assert not scope["complete"] and any("无法按通式回拼" in r for r in scope["review"])


def test_bridges_replace_whole_pairs_and_neighbours_keep_their_shape():
    space = CombinationSpace(frozenset("abc"), {key: frozenset(shape) for key, shape in
                             (("AB","ab"), ("AB2","ab"), ("BC","bc"), ("A","a"), ("B","b"), ("C","c"))})
    expected = {("A","B","C"), ("AB","C"), ("AB2","C"), ("A","BC")}
    assert space.count(lambda: False) == len(expected)
    assert set(space.combinations(lambda: False)) == expected
    assert list(space.neighbours(("AB","C"))) == [("AB2","C")]
    assert space.count(lambda: True) is None
    missing = CombinationSpace(frozenset("abcd"), {"AB":frozenset("ab"), "BC":frozenset("bc")})
    assert missing.count(lambda: False) == 0 and not list(missing.combinations(lambda: False))
    with pytest.raises(ValueError):
        CombinationSpace(frozenset("abc"), {"bad":frozenset()})


def test_uneven_partial_searches_do_not_rank_by_their_lower_bounds():
    a = dict(passed=True, after=146, scope_complete=False, extras=16, rejected=0, classes=2)
    b = dict(a, extras=0)
    assert _rank(a) == _rank(b)
    b["classes"] = 3
    assert _rank(a) > _rank(b) and "类别" in _lower_priority(a, b)
    a.update(scope_complete=True)
    b.update(scope_complete=True)
    assert _rank(a) < _rank(b) and "额外结构" in _lower_priority(b, a)
