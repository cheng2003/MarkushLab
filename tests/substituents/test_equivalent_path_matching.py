"""Independent symmetric-ring controls for the provided-formula workflow."""

from itertools import product
from random import Random

import pytest
from rdkit import Chem

from markush.chemistry import import_csv, molecule, normalize_markush_smiles, rebuild
from markush.substituents.drawing.catalog import catalog
from markush.substituents.drawing.scratch import job_payload, job_key


def trial(core, targets, protected=(), **options):
    rows = import_csv(
        ("id,smiles\n" + "".join(f"p{i},{s}\n" for i, s in enumerate(targets))).encode(),
        retain_unspecified=True,
    )
    assert not any(r["problems"] for r in rows)
    return job_payload(
        dict(core=normalize_markush_smiles(core)),
        None,
        False,
        "",
        rows,
        {"history": {}, "protected": list(protected)},
        **options,
    )


@pytest.mark.parametrize(
    "arm,site", [("C", "[*:8]"), ("CC", "[C1-C3]"), ("CCC", "[*:13]"), ("CCCC", "[*:2]"), ("OC", "[*:7]")]
)
def test_one_definition_keeps_both_configurations_and_duplicate_rows(arm, site):
    rng = Random(8834 + len(arm))
    targets = []
    for tag, shuffle in product(("@", "@@"), (False, True)):
        src = molecule(f"F[C@H]1{arm}[C{tag}H](Br){arm[::-1]}1")
        order = list(range(src.GetNumAtoms()))
        if shuffle:
            rng.shuffle(order)
        targets.append(Chem.MolToSmiles(Chem.RenumberAtoms(src, order), canonical=False))
    data = trial(f"FC1{site}C(Br){arm[::-1]}1", targets + [targets[0]], protected=["p4"])
    result = catalog(data)
    assert result["auto_ids"] == result.get("equivalent_path_ids") == ["p0", "p1", "p2", "p3"]
    assert result["protected_ids"] == ["p4"]
    assert result["core"] == data["formula"]["core"]
    assert not result["pending"] and not result["families"]
    assert len({r["key"] for r in data["records"]}) == 2
    for row in data["records"][:4]:
        proof = {}
        parts = result["auto"][row["id"]]
        assert rebuild(result["core"], parts, input_key=row["key"], evidence=proof) == row["key"]
        assert len(proof["centers"]) == 2
        assert rebuild(result["core"], parts) == proof["base"] != row["key"]


def test_fixed_ring_and_real_alternatives():
    data = trial("FC1CCC([*:9]C#N)CC1", ["F[C@H]1CC[C@@H](OCC#N)CC1"])
    result = catalog(data)
    assert result["auto_ids"] == ["p0"]
    assert result["equivalent_path_ids"] == ["p0"]


def test_conflicts_limits_old_jobs_and_pins(monkeypatch):
    from markush.chem import input_chirality

    target = "F[C@H]1CC[C@@H](Br)CC1"
    core = "FC1[C1-C3]C(Br)CC1"
    fresh = trial(core, [target])
    old = trial(core, [target], equivalent_paths=False)
    assert job_key("a", old) != job_key("a", fresh)
    assert catalog(old)["pending"][0]["diagnosis"]["kind"] == "stereo_mapping"
    pinned = trial(core, [target], pins=[dict(core=fresh["formula"]["core"], atoms=[1])])
    mismatch = trial("F[C@H]1CC[C@H](Br)[*:9]1", [target])
    invalid = trial("FC1[C1-C1]C(Br)CC1", [target])
    for payload in (pinned, mismatch, invalid):
        result = catalog(payload)
        assert result["pending"] and not result.get("equivalent_path_ids")
    monkeypatch.setattr(input_chirality, "_LIMIT", 1)
    assert catalog(fresh)["pending"][0]["code"] == "search_limited"


def test_distinct_attachment_cuts_are_not_chosen_by_the_path_rule():
    data = trial("FC1CCC([*:9]C[*:8])CC1", ["F[C@H]1CC[C@@H](OCCN)CC1"])
    result = catalog(data)
    assert result["equivalent_path_ids"] == ["p0"]
    assert not result["auto"] and not result["pending"]
    (family,) = result["families"]
    assignments = [o["assignments"]["p0"] for o in family["options"]]
    assert len({tuple(sorted(parts)) for parts in assignments}) == len(assignments) == 2
    key = data["records"][0]["key"]
    for parts in assignments:
        assert rebuild(result["core"], parts, input_key=key) == key


def test_one_branched_path_or_two_independent_sites_cannot_be_collapsed():
    for core, target in [
        ("FC1[*:8]C(Cl)([C1-C3]Br)N1C", "F[C@H]1N(C)[C@@](Cl)(CBr)N1C"),
        ("FC1[*:8]C(Cl)[*:9]1", "F[C@H]1CC[C@@H](Cl)CC1"),
    ]:
        result = catalog(trial(core, [target]))
        assert not result["auto"] and not result.get("equivalent_path_ids")
        assert result["pending"]


def test_policy_does_not_leak_into_automatic_search_or_replayed_drafts():
    from markush.chemistry import decompose
    from markush.chem.equivalent_paths import path_policy, path_search
    from markush.substituents.matching.candidates import solve_rows

    data = trial("FC1[C1-C3]C(Br)CC1", ["F[C@H]1CC[C@@H](Br)CC1"])
    assert catalog(data)["auto_ids"] == ["p0"]
    assert not solve_rows(data["formula"], data["records"])[0]
    assert not decompose(data["records"], data["formula"]["core"])["groups"]
    with pytest.raises(RuntimeError), path_policy(True):
        with path_policy(False):
            assert path_search.get() is False
        assert path_search.get() is True
        raise RuntimeError
    assert path_search.get() is None


def test_mixed_preview_retains_unrelated_failures():
    data = trial(
        "FC1[C1-C3]C(Cl)CC1",
        ["F[C@H]1CC[C@@H](Cl)CC1", "BrC1CCC(Cl)CC1", "FC1COC(Cl)CC1", "F[C@H]1C[C@@H](Cl)CC1"],
    )
    result = catalog(data)
    assert result["auto_ids"] == ["p0", "p3"]
    assert result["equivalent_path_ids"] == ["p0"]
    assert [p["diagnosis"]["kind"] for p in result["pending"]] == ["fixed_part", "chain_domain"]


@pytest.mark.parametrize("core", ["[*:1]C1[*:8]C([*:2])CC1", "FC1[*:8]C(F)CC1"])
def test_equivalent_arms_with_exchangeable_ends_do_not_decide_other_sites(core):
    data = trial(core, ["F[C@H]1CC[C@@H](F)CC1"])
    result = catalog(data)
    assert not result["auto"] and not result.get("equivalent_path_ids")
    assert result["pending"] or result["families"]


def test_untrusted_source_does_not_borrow_an_identical_rows_evidence():
    data = trial("FC1[C1-C3]C(Br)CC1", ["F[C@H]1CC[C@@H](Br)CC1"] * 2)
    data["records"][0]["raw"] = "NCC"
    result = catalog(data)
    assert result["equivalent_path_ids"] == result["auto_ids"] == ["p1"]
    assert [p["id"] for p in result["pending"]] == ["p0"]
