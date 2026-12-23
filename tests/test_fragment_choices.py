"""Independent per-position expectations for whole-fragment choices."""
from copy import deepcopy

import pytest
from rdkit import Chem

from markush.contracts import DrawingPreview
from markush.fragment_choices import build_book, menu, resolve
from markush.fragment_index import fragment_index
from markush.stage1_changes import Stage1Conflict
from markush.stage1_drawing import catalog, resolve_choices
from review_examples import series
from test_fragment_networks import dataset


def prepare(core=None, values=None):
    data = dataset(*(series("12") if core is None else (core, values)))
    trial = catalog(data)
    trial["_fragment_index"] = fragment_index(data, trial)
    book = build_book(data, trial)
    trial["_fragment_book"] = book
    return data, trial, book


def pick(fragment, n, ids=None):
    cut, = [c for c in fragment["cuts"] if len(c["segments"][0]["atoms"]) == n]
    return dict(fragment=fragment["id"], cut=cut["id"], ids=ids or list(cut["options_by_id"]))


def body_for(trial, picks, *, held=()):
    values, waiting = resolve(trial["_fragment_book"], picks)
    selections = []
    for f in trial["families"]:
        for o in f["options"]:
            ids = [i for i in f["ids"] if values.get(i) == o["key"] and i not in held]
            if ids:
                selections.append(dict(ids=ids, option=o["key"], family=f["key"]))
    return DrawingPreview(job_id="job", expected_head=None, selections=selections, fragment_picks=picks)


def test_single_choice_is_translated_to_local_options_not_family_numbers():
    data, trial, book = prepare()
    fragment, = book["fragments"]
    assert len(fragment["cuts"]) == 2 and len(fragment["rows"]) == 12
    chosen = pick(fragment, 2)
    body = body_for(trial, [chosen])
    assert len(body.selections) > 1
    applied, _, _, _ = resolve_choices(trial, body)
    assert len(applied) == 12
    for i, parts in applied.items():
        target = next(t for t in parts if t.startswith("R1="))
        assert Chem.MolFromSmiles(target[3:]).GetNumHeavyAtoms() == 2
        assert next(t for t in parts if not t.startswith("R")) == next(
            t for f in trial["families"] if i in f["ids"]
            for t in f["options"][0]["assignments"][i] if not t.startswith("R"))


def test_two_regions_are_joined_only_by_intersecting_full_row_candidates():
    _, trial, book = prepare("FC([*:1][*:2])C([*:3][*:4])N", ["FC(CCO)C(CCN)N"])
    first, second = sorted(book["fragments"], key=lambda f: f["sites"])
    a, b = pick(first, 2), pick(second, 1)
    assert resolve(book, [a]) == ({}, {"001"})
    body = body_for(trial, [a, b])
    applied = resolve_choices(trial, body)[0]
    lengths = {term.split("=")[0]: Chem.MolFromSmiles(term.split("=")[1]).GetNumHeavyAtoms()
               for term in applied["001"]}
    assert lengths == {"R1": 2, "R2": 1, "R3": 1, "R4": 2}
    changed = deepcopy(book)
    for fragment in changed["fragments"]:
        for c in fragment["cuts"]:
            if c["id"] == b["cut"]:
                c["options_by_id"]["001"] = ["impossible"]
    with pytest.raises(Stage1Conflict):
        resolve(changed, [a, b])


@pytest.mark.parametrize("fault", ["wrong_cut", "other_option", "unknown_row", "repeated", "missing", "excluded"])
def test_invalid_or_stale_fragment_recipes_do_not_authorize_a_save(fault):
    _, trial, book = prepare()
    fragment, = book["fragments"]
    body = body_for(trial, [pick(fragment, 2)])
    original = body.fragment_picks[0]
    if fault == "wrong_cut":
        original.cut = pick(fragment, 1)["cut"]
    elif fault == "other_option":
        body.selections[0].option = next(o["key"] for o in trial["families"][0]["options"]
                                         if o["key"] != body.selections[0].option)
    elif fault == "unknown_row":
        original.ids.append("unknown")
    elif fault == "repeated":
        body.fragment_picks.append(original)
    elif fault == "missing":
        body.selections.pop()
    else:
        body.excluded_ids.append("001")
    with pytest.raises(Stage1Conflict):
        resolve_choices(trial, body)


@pytest.mark.parametrize("problem", ["bonds", "atom", "port", "partial", "assignment", "limit", "rebuild"])
def test_missing_or_inconsistent_evidence_stops_only_affected_row(problem):
    data, trial, _ = prepare()
    g = next(g for g in trial["_fragment_index"]["groups"] if len(g["sites"]) == 2)
    source = g["fragments"][0]["sources"][0]
    key = source["id"]
    option = next(f for f in trial["families"] if key in f["ids"])["options"][0]
    if problem == "bonds":
        source["bond_map"].reverse()
    elif problem == "atom":
        source["atom_map"][0] = source["atom_map"][1]
    elif problem == "port":
        source["ports"][0]["anchor"] = source["atom_map"][0]
    elif problem == "partial":
        source["choices"] += 1
    elif problem == "assignment":
        del option["assignments"][key]
    elif problem == "limit":
        source["reason"] = "alignment_limit"
    else:
        option["assignments"][key] = []
    book = build_book(data, trial)
    fragment, = book["fragments"]
    assert len(fragment["rows"]) == 12
    assert fragment["rows"][0]["state"] in ("mapping", "rebuild", "review")
    assert all(len(c["options_by_id"]) == 11 and key not in c["options_by_id"] for c in fragment["cuts"])
    with pytest.raises(Stage1Conflict):
        resolve(book, [pick(fragment, 1, [key])])


def test_one_failed_region_cannot_be_overridden_by_a_different_region():
    data, trial, _ = prepare("FC([*:1][*:2])C([*:3][*:4])N", ["FC(CCO)C(CCN)N"])
    trial["_fragment_index"]["groups"][1]["fragments"][0]["sources"][0]["bond_map"].reverse()
    book = build_book(data, trial)
    assert len(book["fragments"]) == 2
    assert all(f["rows"][0]["state"] == "mapping" and all(not c["options_by_id"] for c in f["cuts"])
               for f in book["fragments"])


def test_preference_can_change_ranking_never_eligibility_or_saved_assignments():
    _, trial, book = prepare()
    snapshot = deepcopy(book)
    first, = menu(book, trial, "R1 为亚甲基")["fragments"]
    second, = menu(book, trial, "末端为羟基")["fragments"]
    assert first["cuts"][0]["id"] == pick(first, 1)["cut"]
    assert second["cuts"][0]["id"] == pick(second, 2)["cut"]
    assert all([c["preference"] for c in item["cuts"]] == [True, False] for item in [first, second])
    assert {c["id"]: c["options_by_id"] for c in first["cuts"]} == {
        c["id"]: c["options_by_id"] for c in second["cuts"]}
    assert book == snapshot


def test_short_direct_bond_and_hydrogen_assignments_are_distinct():
    _, trial, book = prepare("F[*:1][*:2]", ["FC"])
    fragment, = book["fragments"]
    a, b = pick(fragment, 0), pick(fragment, 1)
    assert a["cut"] != b["cut"]
    zero = resolve_choices(trial, body_for(trial, [a]))[0]["001"]
    hydrogen = resolve_choices(trial, body_for(trial, [b]))[0]["001"]
    assert any(t.startswith("R1=") and t.count("*") == 2 for t in zero)
    assert any(t.startswith("R2=") and "[H]" in t for t in hydrogen)


@pytest.mark.parametrize("core,values", [
    series("complex"), series("remote"),
    ("F[*:8]([*:23])[*:25]", ["FC(O)N", "FC(N)O", "FC(N)S"]),
    ("F[*:7][*:4]Cl", ["FCCOCl", "FCCCOCl", "FC/C=C/COCl", "FC/C=C\\COCl"]),
])
def test_cut_and_fragment_identity_are_stable_after_input_reencoding(core, values):
    def recipes(values):
        _, _, book = prepare(core, values)
        assert book["fragments"] and all(f["cuts"] for f in book["fragments"])
        return {(f["id"], cut["id"]): sorted(cut["options_by_id"])
                for f in book["fragments"] for cut in f["cuts"]}
    alternate = [Chem.MolToSmiles(m, canonical=False, rootedAtAtom=m.GetNumAtoms()-1)
                 for m in map(Chem.MolFromSmiles, values)]
    assert recipes(values) == recipes(alternate)


def test_alternate_equivalent_branch_does_not_hide_an_independently_mapped_cut():
    core = "Fc1cc([*:1][*:2])ccc1[*:3]"
    _, trial, book = prepare(core, ["Fc1cc(C#CC(C)(C)O)ccc1Cl", "Fc1cc(C#CC(C)(C)O)ccc1Br"])
    item, = book["fragments"]
    assert all(r["state"] == "available" and r["deferred"] == 1 for r in item["rows"])
    assert sorted(len(c["segments"][0]["atoms"]) for c in item["cuts"]) == [2, 5]
    assert all(len(f["options"]) == 3 for f in trial["families"])
    assert all(len(c["options_by_id"]) == 2 for c in item["cuts"])
    assert not trial["auto"]
    selected = resolve_choices(trial, body_for(trial, [pick(item, 2)]))[0]
    assert len(selected) == 2
    for parts in selected.values():
        r1 = Chem.MolFromSmiles(next(t[3:] for t in parts if t.startswith("R1=")))
        assert r1.GetNumHeavyAtoms() == 2 and r1.HasSubstructMatch(Chem.MolFromSmarts("C#C"))
    # A symmetric methyl cut may still be chosen by hand but never as this bulk choice.
    forged = body_for(trial, [pick(item, 2)])
    f = trial["families"][0]
    allowed = {opt for c in item["cuts"] for opt in c["options_by_id"]["001"]}
    forged.selections[0].option, = [o["key"] for o in f["options"] if o["key"] not in allowed]
    with pytest.raises(Stage1Conflict):
        resolve_choices(trial, forged)


def test_one_unambiguous_cut_does_not_automatically_select_an_equivalent_branch():
    _, trial, book = prepare("F[*:1][*:2]", ["FCC(C)C"])
    item, = book["fragments"]
    assert len(item["cuts"]) == 1 and item["rows"][0]["deferred"] == 1
    assert not trial["auto"] and resolve(book, []) == ({}, set())
