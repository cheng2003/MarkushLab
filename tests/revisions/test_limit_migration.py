"""Explicit combinations must retain their own products even without a matching CSV row."""
from copy import deepcopy

import pytest

from markush import stage1_mutations
from markush.chemistry import rebuild
from markush.stage1_mutations import combo_key, inherited_limit_owners, migrate_limits, unresolved_limits


def _group(core, *combos):
    return dict(name="G", core=core, assignments={}, combinations=deepcopy(list(combos)))


def _claims(*combos):
    return [{"id": "C1"}, {"id": "C2", "parent": "C1", "combinations": {"G": deepcopy(list(combos))}}]


@pytest.mark.parametrize("old,new", [
    ("[*:4]c1ccnc([*:7])c1", "[*:7]c1ccnc([*:4])c1"),
    ("[*:4]c1ccc(C(=O)N[*:7])cc1", "[*:7]c1ccc(C(=O)N[*:4])cc1"),
])
@pytest.mark.parametrize("mapping", [{4: 7, 7: 4}, None])
def test_unobserved_pair_and_dependent_claim_keep_their_original_products(old, new, mapping):
    observed, extra = ["CC[*:4]", "C[*:7]"], ["C[*:4]", "CCC[*:7]"]
    before, claims = _group(old, observed, extra), _claims(extra)
    before["assignments"] = {"only": observed}
    rows = [{"id": "only", "key": rebuild(old, observed), "problems": []}]
    after, current = deepcopy(before), deepcopy(claims)
    after.update(core=new, assignments={"only": ["CC[*:7]", "C[*:4]"]})
    changes = unresolved_limits(before, after, claims, current)
    assert {issue["claim_id"] for issue in changes} == {None, "C2"}
    assert all(issue["lost"] and issue["gained"] for issue in changes)

    migrate_limits(before, after, claims, current, rows, site_mapping=mapping)
    assert not unresolved_limits(before, after, claims, current)
    assert after["combinations"][0] == after["assignments"]["only"]
    assert combo_key(after["combinations"][1]) == combo_key(["C[*:7]", "CCC[*:4]"])
    assert current[1]["combinations"]["G"] == after["combinations"][1:]
    assert set(after["assignments"]) == {"only"}
    assert len(rows) == 1 and before["combinations"] == [observed, extra] and claims == _claims(extra)


def test_edited_allowlist_and_inherited_child_are_independent():
    extra = ["C[*:4]", "CCC[*:7]"]
    before, claims = _group("[*:4]c1ccnc([*:7])c1", extra), _claims(extra)
    manual = ["Br[*:4]", "F[*:7]"]
    after, current = _group("[*:7]c1ccnc([*:4])c1", manual), deepcopy(claims)
    assert inherited_limit_owners(before, after, claims, current) == {"C2"}
    migrate_limits(before, after, claims, current, [], site_mapping={4: 7, 7: 4})
    assert after["combinations"] == [manual]
    assert current[1]["combinations"]["G"] != [extra]
    assert [issue["claim_id"] for issue in unresolved_limits(before, after, claims, current)] == [None]

    after = _group(after["core"], extra)
    current = _claims(manual)
    assert inherited_limit_owners(before, after, claims, current) == {None}
    migrate_limits(before, after, claims, current, [], site_mapping={4: 7, 7: 4})
    assert current == _claims(manual)
    assert [issue["claim_id"] for issue in unresolved_limits(before, after, claims, current)] == ["C2"]


def test_proven_relabeling_preserves_an_allowance_even_when_its_input_is_pending():
    terms = ["F[C@H](Cl)[*:1]", "X1=N"]
    before = _group("Fc1cc[cH:1]cc1[*:1]", terms)
    before.update(x_sites=1, atom_choices={"X1": ["C", "N"]}, assignments={"pending": terms})
    after = deepcopy(before)
    after.update(core="Fc1cc[cH:1]cc1[*:9]", assignments={"pending": []})
    # Even a missing or invalid input must not erase the independent allowed combination.
    migrate_limits(before, after, [], [], [{"id": "pending", "problems": ["duplicate_id"]}],
                   site_mapping={1: 9})
    assert after["assignments"] == {"pending": []}
    assert combo_key(after["combinations"][0]) == combo_key(["F[C@H](Cl)[*:9]", "X1=N"])
    assert not unresolved_limits(before, after, [], [])


def test_owner_filter_never_evaluates_or_blocks_explicit_manual_changes(monkeypatch):
    before = _group("OC[*:1]", ["F[*:1]"])
    after = _group("O[*:2]", ["Cl[*:2]"])
    source = _claims(["CC[*:1]"])
    current = deepcopy(source)
    owners = inherited_limit_owners(before, after, source, current)
    assert owners == {"C2"}

    def verify_only_inherited(core, parts, **kwargs):
        assert not any(part.startswith(("F", "Cl")) for part in parts)
        return rebuild(core, parts, **kwargs)

    monkeypatch.setattr(stage1_mutations, "rebuild", verify_only_inherited)
    issues = unresolved_limits(before, after, source, current, owners=owners)
    assert [issue["claim_id"] for issue in issues] == ["C2"]
    migrate_limits(before, after, source, current, [])
    assert not unresolved_limits(before, after, source, current, owners=owners)
    assert after["combinations"] == [["Cl[*:2]"]]

    manual = _claims(["F[*:2]"])
    owners = inherited_limit_owners(before, after, source, manual)
    assert not owners
    assert not unresolved_limits(before, after, source, manual, owners=owners)


def test_unchanged_explicit_row_is_not_retargeted_to_a_wrong_source_input():
    before = _group("O[*:1]", ["C[*:1]"])
    before["assignments"] = {"x": ["C[*:1]"]}
    after = deepcopy(before)
    after["assignments"]["x"] = ["CC[*:1]"]
    migrate_limits(before, after, [], [], [{"id": "x", "problems": [], "key": rebuild("O[*:1]", ["CC[*:1]"])}])
    assert after["combinations"] == before["combinations"]


def test_new_boundary_is_solved_against_old_product_not_input_union():
    before = _group("OC[*:4]", ["CC[*:4]"], ["[13CH3][*:4]"])
    after = {**before, "core": "O[*:7]"}
    claims = _claims(before["combinations"][1])
    current = deepcopy(claims)
    migrate_limits(before, after, claims, current, [])
    assert not unresolved_limits(before, after, claims, current)
    assert all(rebuild(after["core"], new) == rebuild(before["core"], old)
               for old, new in zip(before["combinations"], after["combinations"], strict=True))
    assert current[1]["combinations"]["G"] == [after["combinations"][1]]
    assert before["combinations"] == [["CC[*:4]"], ["[13CH3][*:4]"]]


@pytest.mark.parametrize("new", ["N[*:2]", "[*:2]C[*:3]"])
def test_incompatible_or_ambiguous_core_keeps_unresolved_terms_and_reports_both_owners(new):
    extra = ["CC[*:1]"]
    before = _group("O[*:1]", extra)
    after = _group(new, extra)
    claims = _claims(extra)
    current = deepcopy(claims)
    migrate_limits(before, after, claims, current, [])
    assert after["combinations"] == [extra] and current == claims
    issues = unresolved_limits(before, after, claims, current)
    assert {issue["claim_id"] for issue in issues} == {None, "C2"}
    assert all(issue["invalid_after"] == 1 and issue["lost"] == 1 for issue in issues)


def test_planner_cannot_inject_an_unrelated_pair():
    extra = ["CO[*:1]"]
    before = _group("c1ccccc1[*:1]", extra)
    after = _group("c1ccccc1[*:1][*:2]", extra)
    wrong = ["R1=S([*:1])[*:3]", "R2=C[*:3]"]
    assert rebuild(after["core"], wrong) != rebuild(before["core"], extra)

    def planner(group, rows):
        return {"assignments": {row["id"]: wrong for row in rows}}

    migrate_limits(before, after, [], [], [], planner=planner)
    assert after["combinations"] == [extra]
    assert unresolved_limits(before, after, [], [])


def test_invalid_source_or_missing_clause_is_never_counted_as_verified():
    invalid = ["F[*:7]"]
    before = _group("O[*:1]", invalid)
    after = _group("N[*:7]", invalid)
    claims = _claims(invalid)
    migrate_limits(before, after, claims, [], [])
    issues = unresolved_limits(before, after, claims, [])
    assert {issue["claim_id"] for issue in issues} == {None, "C2"}
    assert all(issue["invalid_before"] == 1 for issue in issues)
    assert all(issue["group"] == "G" and issue["reason"] for issue in issues)
