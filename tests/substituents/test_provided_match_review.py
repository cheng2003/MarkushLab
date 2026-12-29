"""Synthetic controls for per-input matching. No batch fixtures or project data."""

from copy import deepcopy
from io import BytesIO
from itertools import product
from random import Random

import pytest
from openpyxl import Workbook
from rdkit import Chem

from markush.chemistry import import_csv, molecule, normalize_markush_smiles, identity, rebuild
from markush.substituents.drawing.catalog import catalog
from markush.projects.spreadsheet import import_xlsx
from markush.substituents.drawing.recovery_advice import recovery_advice
from markush.substituents.drawing.scratch import job_payload, job_key

BASE = "FC1[C1-C3]C(Cl)CC1"
TARGET = "F[C@H]1CC[C@@H](Cl)CC1"


def batch(core, targets, protected=()):
    """Replay the previous job version with its original per-arm diagnosis."""
    rows = import_csv(
        ("id,smiles\n" + "".join(f"u{i},{v}\n" for i, v in enumerate(targets))).encode(),
        retain_unspecified=True,
    )
    assert not any(r["problems"] for r in rows)
    formula = dict(core=normalize_markush_smiles(core))
    return job_payload(formula, None, False, "", rows, {"history": {}, "protected": list(protected)},
                       equivalent_paths=False)


def diagnostic(trial, key="u0"):
    return next(p for p in trial["pending"] if p["id"] == key)


def test_distinct_failures_are_not_one_generic_mismatch():
    data = batch(BASE, [TARGET, "BrC1CCC(Cl)CC1", "FC1COC(Cl)CC1", "F[C@H]1C[C@@H](Cl)CC1"])
    original = deepcopy(data)
    result = catalog(data)
    assert data == original
    assert result["auto_ids"] == ["u3"]
    assert not result["families"]
    a, b, c = [diagnostic(result, k) for k in ("u0", "u1", "u2")]
    assert a["code"] == "ownership_pending"
    assert a["diagnosis"]["kind"] == "stereo_mapping"
    assert a["diagnosis"]["sites"] == ["R1"]
    assert b["diagnosis"]["kind"] == "fixed_part"
    assert b["diagnosis"]["core_atoms"] and not b["diagnosis"].get("source_atoms")
    assert c["diagnosis"]["kind"] == "chain_domain"
    assert c["diagnosis"]["sites"] == ["R1"]
    assert "O" in [
        molecule(data["records"][2]["raw"]).GetAtomWithIdx(i).GetSymbol()
        for i in c["diagnosis"]["source_atoms"]
    ]
    assert "u0" not in result["auto"]
    assert "u0" not in result["cut_ids"]


@pytest.mark.parametrize("n,site", [(1, "[*:8]"), (2, "[C1-C3]"), (3, "[*:13]")])
def test_review_both_arcs_and_retry_explicit_drawing(n, site):
    # Independently assigned graph topology: the only possible paths are the
    # disjoint n-atom arms between the F- and Br-bearing carbon atoms.
    rng = Random(6123 + n)
    arm = "C" * n
    core = f"FC1{site}C(Br){arm}1"
    for right, shuffle in product(("@", "@@"), (False, True)):
        mol = molecule(f"F[C@H]1{arm}[C{right}H](Br){arm}1")
        order = list(range(mol.GetNumAtoms()))
        if shuffle:
            rng.shuffle(order)
        target = Chem.MolToSmiles(Chem.RenumberAtoms(mol, order), canonical=False)
        # Recompute the expected atom numbers from the input order only.
        raw = molecule(target)
        blocked = {a.GetIdx() for a in raw.GetAtoms() if a.GetDegree() == 3}
        assert len(blocked) == 2
        expected = [
            {a.GetIdx() for a in raw.GetAtoms() if a.GetAtomicNum() == 6 and a.GetIdx() not in blocked}
        ]
        start = min(expected[0])
        arm_a = {
            i
            for i in expected[0]
            if i == start or set(Chem.GetShortestPath(raw, start, i)).isdisjoint(blocked)
        }
        expected = {frozenset(arm_a), frozenset(expected[0] - arm_a)}
        data = batch(core, [target])
        result = catalog(data)
        detail = diagnostic(result)["diagnosis"]
        opts = detail["alternatives"]
        assert len(opts) == 2
        assert {frozenset(o["atoms"]) for o in opts} == expected
        assert len({o["suggested_core"] for o in opts}) == 2
        for o in opts:
            retry = catalog(batch(o["suggested_core"], [target]))
            assert not retry["pending"]
            parts = retry["auto"].get("u0") or retry["families"][0]["options"][0]["assignments"]["u0"]
            assert rebuild(retry["core"], parts) == identity(raw)
        assert result["core"] == data["formula"]["core"]


def test_fresh_job_key_and_guards():
    data = batch(BASE, [TARGET, TARGET], protected=["u0"])
    old = deepcopy(data)
    old.pop("match_review", None)
    assert job_key("mock", old) != job_key("mock", data)
    assert not diagnostic(catalog(old), "u1").get("diagnosis")
    trial = catalog(data)
    assert trial["protected_ids"] == ["u0"]
    assert not {x["id"] for x in trial["pending"]} & {"u0"}
    data["pins"] = [dict(core=data["formula"]["core"], atoms=[1])]
    assert not diagnostic(catalog(data), "u1").get("diagnosis")


def test_no_guess_on_explicit_conflict_or_unknown_stereo():
    data = batch("F[C@H]1CC[C@H](Cl)[*:9]1", [TARGET])
    assert not diagnostic(catalog(data)).get("diagnosis")
    plain = batch(BASE, ["FC1CCC(Cl)CC1"])
    assert catalog(plain)["auto_ids"] == ["u0"]
    assert plain["records"][0]["warnings"] == ["unspecified_stereo"]


def test_mapping_limit_retains_no_proposals(monkeypatch):
    from markush.chem import input_chirality

    monkeypatch.setattr(input_chirality, "_LIMIT", 1)
    item = diagnostic(catalog(batch(BASE, [TARGET])))
    assert item["code"] == "search_limited"
    assert item["diagnosis"]["kind"] == "mapping_limit"
    assert not item["diagnosis"].get("alternatives")


def test_plain_terminal_wrong_scaffold_reports_only_proven_atoms():
    result = catalog(batch("NCCO[*:4]", ["CCCOF", "NCCOCl"]))
    assert result["auto_ids"] == ["u1"]
    evidence = diagnostic(result)["diagnosis"]
    assert evidence["kind"] == "fixed_part"
    assert all(molecule(result["core"]).GetAtomWithIdx(i).GetAtomicNum() for i in evidence["core_atoms"])
    assert not evidence.get("source_atoms")


def test_mixed_atom_variable_excluded_from_fixed_highlight():
    data = batch("NC[O:1]C[*:3]", ["NCSCF", "CCSCF"])
    data["formula"].update(x_sites=1, atom_choices={"X1": ["O", "S"]})
    result = catalog(data)
    assert result["auto_ids"] == ["u0"]
    detail = diagnostic(result, "u1")["diagnosis"]
    assert detail["kind"] == "fixed_part"
    core = molecule(result["core"])
    assert all(not core.GetAtomWithIdx(i).GetAtomMapNum() for i in detail["core_atoms"])


def test_batch_deadline_and_untrusted_atom_order(monkeypatch):
    from markush.substituents.drawing import match_review

    data = batch(BASE, [TARGET])
    original = deepcopy(data)
    data["records"][0]["raw"] = "NCC"
    assert not diagnostic(catalog(data)).get("diagnosis")
    monkeypatch.setattr(match_review, "BATCH_SECONDS", 0)
    limited = diagnostic(catalog(original))
    assert limited["code"] == "search_limited" and "alternatives" not in limited["diagnosis"]


@pytest.mark.parametrize("reverse", [False, True])
def test_workbook_keeps_duplicate_structures_and_per_id_decisions(reverse):
    # Equal structures remain separate decisions even when the row order changes.
    book = Workbook()
    book.active.append(["说明", "SMILES", "ID"])
    entries = [["one", TARGET, "alpha"], ["two", TARGET, "beta"], ["three", TARGET, "gamma"]]
    for item in entries[::-1] if reverse else entries:
        book.active.append(item)
    buffer = BytesIO()
    book.save(buffer)
    records = import_xlsx(buffer.getvalue(), retain_unspecified=True)
    data = job_payload(
        dict(core=normalize_markush_smiles(BASE)),
        None,
        False,
        "",
        records,
        {"history": {}, "protected": ["gamma"]},
        equivalent_paths=False,
    )
    trial = catalog(data)
    assert trial["protected_ids"] == ["gamma"]
    assert not trial["auto_ids"] and not trial["families"]
    assert {p["id"] for p in trial["pending"]} == {"alpha", "beta"}
    advice = recovery_advice("batch", trial, records, eligible=True)
    assert advice["next"] == "choose" and "2 条" in advice["summary"]
    assert not advice["options"]
