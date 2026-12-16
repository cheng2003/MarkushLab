"""Read-only first drawing suggestions with independent checks and a temporary HTTP project."""
from copy import deepcopy

import pytest

from markush import stage1_candidates as candidates
from markush.chemistry import core_site_labels, import_csv, normalize_markush_smiles, rebuild
from markush.stage1_drawing import catalog
from markush.stage1_mutations import combo_key
from test_stage_01 import project_client
from test_stage1_drawing import save, setup, start
from test_workflow import good


CORE = "COc1ncc([*:5])cc1"
BATCH = ("COc1ncc(F)cc1", "COc1ncc(Br)cc1Cl", "COc1ncc(O)cc1C#N")


def drawing(core=CORE, targets=BATCH):
    data = "id,SMILES\n"+"".join(f"M{i},{value}\n" for i, value in enumerate(targets))
    rows = import_csv(data.encode())
    result = catalog(dict(records=rows, formula=dict(core=normalize_markush_smiles(core)), protected=[], history={}))
    return result, rows


def verify_hint(core, targets, expected):
    trial, rows = drawing(core, targets)
    original = deepcopy((trial, rows))
    proposal = candidates.suggest_missing_site(trial, rows)
    assert (trial, rows) == original
    assert proposal and proposal["core"] == normalize_markush_smiles(expected)
    assert proposal["after"] == len(rows)
    assert proposal["recovered_ids"] == [item["id"] for item in trial["pending"]]
    number = int(proposal["label"][1:])
    assert core_site_labels(proposal["core"]) == {**core_site_labels(trial["core"]), number:f"R{number}"}
    retried, _ = drawing(proposal["core"], targets)
    assert not retried["pending"] and not retried["families"]
    for row in rows:
        parts = retried["auto"][row["id"]]
        assert rebuild(proposal["core"], parts) == row["key"]
        if row["id"] in trial["auto"]:
            assert combo_key(parts) == combo_key([*trial["auto"][row["id"]], f"[H][*:{number}]"])


@pytest.mark.parametrize("core,targets,expected", [
    (CORE, BATCH, CORE+"[*:1]"),
    (CORE, BATCH[1:], CORE+"[*:1]"),
    (CORE, ("COc1ncccc1", "COc1ncc(F)cc1Cl"), CORE+"[*:1]"),
    (CORE.replace("[*:5]", "[环A]"), BATCH, "COc1ncc([环A])cc1[*:2]"),
    (CORE+" |$;;;;;;R1;;$|", BATCH, CORE+"[*:2] |$;;;;;;R1;;;$|"),
    ("COc1ncc([*:4])c([*:9])c1", ("COc1ncc(N)c(O)c1","COc1ncc(Cl)c(C#N)c1Br"),
     "COc1ncc([*:4])c([*:9])c1[*:1]"),
    ("N#Cc1nnc([*:4])c2ccccc12", ("N#Cc1nnc(OC)c2ccccc12","N#Cc1nnc(F)c2cc(Br)ccc12"),
     "N#Cc1nnc([*:4])c2cc([*:1])ccc12"),
    ("O=C1NCC2(CC2)Cc2ncc([*:3])cc21", ("O=C1NCC2(CC2)Cc2ncc(Cl)cc21","O=C1NCC2(CC2)Cc2ncc(F)c(OC)c21"),
     "O=C1NCC2(CC2)Cc2ncc([*:3])c([*:1])c21"),
    ("CC(=O)NC[C@@H](F)c1ncc([*:7])cc1", ("CC(=O)NC[C@@H](F)c1ncc(C#N)cc1","CC(=O)NC[C@@H](F)c1ncc(N)cc1Cl"),
     "CC(=O)NC[C@@H](F)c1ncc([*:7])cc1[*:1]"),
    ("CC/C=C/c1ncc([*:7])cc1", ("CC/C=C/c1ncc(C#N)cc1","CC/C=C/c1ncc(N)cc1Cl"), "CC/C=C/c1ncc([*:7])cc1[*:1]"),
    ("Oc1ncc([*:5])cc1", ("Oc1ncc(F)cc1","COc1ncc(Br)cc1"), "[*:1]Oc1ncc([*:5])cc1"),
    ("Cc1cc([*:1])ccc1", ("Cc1cc(F)ccc1","Cc1cc(F)c(Cl)cc1"), "Cc1cc([*:1])c([*:2])cc1"),
])
def test_unique_extension_preserves_every_old_position(core, targets, expected):
    verify_hint(core, targets, expected)


def test_a_distinct_structure_is_needed_to_disambiguate_two_fixed_fluorines():
    core = "Fc1ccc([*:1])cc1"
    targets = ("Fc1ccc(C)cc1", "Fc1ccc(F)c(Cl)c1")
    trial, rows = drawing(core, targets)
    assert not candidates.suggest_missing_site(trial, rows)
    # Both possible sites work for these two rows. No canonical tie breaking.
    for extra in ("c([*:2])c1", "cc1[*:2]"):
        trial, _ = drawing("Fc1ccc([*:1])"+extra, targets)
        assert len(trial["auto"]) == 2
    extended = (*targets, "Fc1ccc(Br)c(Cl)c1")
    # The second substitution fixes the drawing but the old para ring
    # still has two distinct projections for the proposed hydrogen.
    for inputs in (extended, extended[::-1]):
        assert candidates.suggest_missing_site(*drawing(core, inputs)) is None


def test_meta_ring_breaks_projection_symmetry_but_still_needs_both_examples():
    core = "Fc1cc([*:1])ccc1"
    targets = ("Fc1cc(C)ccc1", "Fc1cc(F)c(Cl)cc1")
    assert candidates.suggest_missing_site(*drawing(core, targets)) is None
    for extra in ("c([*:2])cc1", "ccc1[*:2]"):
        trial, _ = drawing("Fc1cc([*:1])"+extra, targets)
        assert len(trial["auto"]) == 2
    extended = (*targets, "Fc1cc(Br)c(Cl)cc1")
    for inputs in (extended, extended[::-1]):
        verify_hint(core, inputs, "Fc1cc([*:1])c([*:2])cc1")


@pytest.mark.parametrize("core,targets", [
    (CORE, BATCH[:1]),
    ("Cc1ccc([*:1])cc1", ("Cc1ccc(F)cc1","Cc1ccc(F)c(Cl)c1")),  # two positions for the old H
    (CORE, (*BATCH, "COc1ncc(Cl)c(Br)c1")),  # incompatible locations
    (CORE, (BATCH[0], "COc1ncc(C)c(Br)c1Cl")),  # two missing sites
    (CORE, (*BATCH, "F/C=C/F")),  # unrelated scaffold
    (CORE, (*BATCH, "broken(")),
    ("[*:1]c1ccccc1", ("Fc1ccccc1","Fc1ccc(Cl)cc1")),  # equally valid R1 and R2
    ("CC(=O)NC[C@@H](F)c1ncc([*:7])cc1", ("CC(=O)NC[C@@H](F)c1ncc(C#N)cc1","CC(=O)NC[C@H](F)c1ncc(N)cc1Cl")),
    ("CC/C=C/c1ncc([*:7])cc1", ("CC/C=C/c1ncc(C#N)cc1",r"CC/C=C\c1ncc(N)cc1Cl")),
])
def test_no_hint_with_gaps_ambiguity_or_stereo_conflict(core, targets):
    assert candidates.suggest_missing_site(*drawing(core, targets)) is None


@pytest.mark.parametrize("state", [
    {"expected_head":"existing"}, {"x_sites":1}, {"protected_ids":["M0"]}, {"excluded_ids":["M0"]},
    {"undoable_ids":["M0"]}, {"families":[{"ids":["M0"]}]},
])
def test_no_extension_for_existing_decisions_or_another_kind_of_uncertainty(state):
    trial, rows = drawing()
    assert candidates.suggest_missing_site({**trial, **state}, rows) is None


def test_timeout_truncation_and_inconsistent_mappings_remain_manual(monkeypatch):
    trial, rows = drawing()
    with monkeypatch.context() as patch:
        times = iter([1, 3])
        patch.setattr(candidates, "monotonic", lambda: next(times))
        assert candidates.suggest_missing_site(trial, rows) is None
    trial["pending"][0]["code"] = "search_limited"
    assert candidates.suggest_missing_site(trial, rows) is None
    trial["pending"][0]["code"] = "template_mismatch"
    trial["auto"]["M0"] = ["F[*:13]"]
    assert candidates.suggest_missing_site(trial, rows) is None


def test_over_budget_and_unspecified_stereo_do_not_offer_a_change(monkeypatch):
    trial, rows = drawing()
    with monkeypatch.context() as patch:
        patch.setattr(candidates, "MAX_GAP_ROWS", len(rows)-1)
        assert candidates.suggest_missing_site(trial, rows) is None
    rows[0]["warnings"] = ["unspecified_stereo"]
    assert candidates.suggest_missing_site(trial, rows) is None


def test_an_assist_is_read_only_and_rechecks_the_new_drawing_separately(project_client):
    data = "id,SMILES\n"+"".join(f"M{i},{value}\n" for i, value in enumerate(BATCH))
    client, root, _, path = setup(project_client, data.encode())
    body, trial = start(client, root, path, core=CORE)
    assert len(trial["auto_ids"]) == 1
    report = good(client.post(path+"/assist", json=body))
    assert "preview_id" not in report and not report["selections"]
    proposed = report["missing_site"]
    assert proposed["after"] == 3 and proposed["recovered_ids"] == ["M1","M2"]
    retry, result = start(client, root, path, core=proposed["core"])
    assert retry["job_id"] != body["job_id"] and len(result["auto_ids"]) == 3
    assert not good(client.post(path+"/assist", json=retry)).get("missing_site")
    assert not good(client.get(root))["project"]["head_id"]
    # The first preview is unaffected. Once a revision exists there is no silent redrawing.
    head = save(client, path, body)
    edited, _ = start(client, root, path, head=head, core=CORE)
    assert not good(client.post(path+"/assist", json=edited)).get("missing_site")
    assert good(client.get(root))["project"]["head_id"] == head
