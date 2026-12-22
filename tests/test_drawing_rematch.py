"""Replay a saved formula without reassigning its interchangeable R sites."""
from copy import deepcopy

import pytest

from markush.drawing_scratch import job_payload
from markush.stage1_candidates import solve_rows
from markush.stage1_drawing import catalog, drawing_context, drawing_key
from markush.stage1_mutations import combo_key
from test_single_formula_review import samples
from test_workspace_v2 import lab, post, upload, wait


def retry(formula, rows, groups, *, locked=(), history=None, pins=None):
    previous = dict(groups=groups, claims=[{}], scope="finite")
    context = drawing_context(previous, [{"id": k} for k in locked], history or {})
    payload = job_payload(formula, "head", False, "digest", rows, context, previous=previous, pins=pins)
    return catalog(payload)


@pytest.mark.parametrize("core,inputs", [
    ("NC([*:2])([*:8])O", ["NC(F)(Cl)O", "NC(Cl)(Br)O", "NC(F)(I)O"]),
    ("C1CC([*:4])([*:17])C1", ["FC1(Cl)CCC1", "BrC1(Cl)CCC1", "FC1(I)CCC1"]),
])
def test_rematch_respects_each_saved_orientation_lock_lesson_and_exception(core, inputs):
    formula, rows = dict(core=core), samples(*inputs)
    _, raw = solve_rows(formula, rows)
    first = catalog(dict(formula=formula, records=rows, protected=[], history={}))
    # Deliberately store the opposite of the default, independently for each row.
    parts = {k: next(p for p in v["options"] if combo_key(p) != combo_key(first["auto"][k]))
             for k, v in raw.items()}
    groups = [dict(formula, name="one", assignments=deepcopy(parts))]
    result = retry(formula, rows[::-1], groups)
    assert result["auto"] == parts and not result["families"]
    lesson = dict(drawing=drawing_key(formula), chosen=list(combo_key(parts["a1"])))
    result = retry(formula, rows, groups, locked=["a0"], history={"a1": lesson})
    assert result["protected_ids"] == ["a0"] and result["undoable_ids"] == ["a1"]
    assert result["auto"] == {"a2": parts["a2"]}
    result = retry(formula, rows, groups, history={"a0": dict(excluded_drawings=[drawing_key(formula)])})
    assert result["excluded_ids"] == ["a0"] and set(result["auto"]) == {"a1", "a2"}
    assert groups[0]["assignments"] == parts


def test_rematch_does_not_guess_missing_changed_or_nonunique_ownership():
    formula = dict(core="NC([*:2])([*:8])O")
    rows = samples("NC(F)(Cl)O", "NC(Cl)(Br)O", "NC(F)(I)O", "NC(F)(Br)O")
    _, options = solve_rows(formula, rows)
    parts = {k: v["options"][0] for k, v in options.items()}
    before = dict(formula, assignments={**parts, "a0": parts["a1"]}, partial_evidence={"a2": ["x"]})
    other = dict(core="NC([*:2])([*:7])O", assignments={"a1": parts["a1"]})
    trial = retry(formula, rows, [before, other])
    assert trial["auto_ids"] == ["a3"] and trial["protected_ids"] == ["a1", "a2"]
    assert [f["ids"] for f in trial["families"]] == [["a0"]]
    assert not retry(formula, rows, [before], pins=[{"label": "locked"}])["auto"]
    for changed in ("NC([*:3])([*:9])O", "NC([*:2])([*:8])S"):
        # A different drawing starts afresh. Never copy a stale prior assignment.
        actual = retry(formula, rows, [dict(before, core=changed)])
        assert actual["protected_ids"] == ["a2"]
        assert actual["auto"] == retry(formula, rows, [], locked=["a2"])["auto"]
        assert actual["auto_ids"] == ["a0", "a1", "a3"]
    assert not retry(formula, rows, [dict(before, combinations=[])])["auto"]


def test_saved_drawing_reopens_without_new_questions_or_a_silent_save(lab):
    client, root, _ = lab
    data = "ID,SMILES\na,NC(F)(Cl)O\nb,NC(Cl)(Br)O\nc,NC(F)(I)O\n"
    batch = upload(client, root, data).json()["batch_id"]
    url = root+"/batches/"+batch+"/drawing"

    def match(head):
        job = post(client, url, json=dict(core="NC([*:2])([*:8])O", expected_head=head))["job_id"]
        trial = wait(client, root+"/jobs/"+job)
        request = dict(job_id=job, expected_head=head)
        report = post(client, url+"/assist", json=request)
        assert report["question_count"] == 0 and not report["selections"]
        assert set(trial["auto"]) == {"a", "b", "c"} and not trial["families"]
        return trial["auto"], post(client, url+"/preview", json=request)

    initial, plan = match(None)
    saved = post(client, url+"/apply", json=dict(expected_head=None, preview_id=plan["preview_id"], confirmed=True))
    assert set(wait(client, root+"/jobs/"+saved["job_id"])["verified_ids"]) == set(initial)
    after, _ = match(saved["revision_id"])
    assert initial == after
    assert client.get(root+"/workspace").json()["project"]["head_id"] == saved["revision_id"]


def test_representative_and_hand_drawing_agree_before_and_after_save(lab):
    from markush.chemistry import molecule
    from test_workspace_compare import comparison

    data = "ID,SMILES\na,NC(F)(Cl)O\nb,NC(Cl)(Br)O\nc,NC(F)(I)O\n"
    client, root, url, body, _ = comparison(lab, data)
    first = client.get(root+"/workspace").json()["batch"]["records"][0]
    selected = [a.GetIdx() for a in molecule(first["key"]).GetAtoms() if a.GetSymbol() in ("N", "C", "O")]
    drawing = url.removesuffix("/representatives")+"/drawing"

    def match(head):
        source = dict(lines=body["lines"], expected_head=head)
        scene = post(client, url+"/align", json=source)
        request = dict(source, basis=scene["basis"], selected=selected, operation="keep")
        option, = post(client, url+"/try", json=request)["proposals"]
        job = post(client, drawing, json=dict(core=option["group"]["core"], expected_head=head))["job_id"]
        trial = wait(client, root+"/jobs/"+job)
        assert set(option["equivalent"]) == set(option["ready_ids"]) == set(trial["auto"]) == {"a","b","c"}
        return job, trial["auto"]

    job, initial = match(None)
    plan = post(client, drawing+"/preview", json=dict(job_id=job, expected_head=None))
    saved = post(client, drawing+"/apply", json=dict(expected_head=None, preview_id=plan["preview_id"], confirmed=True))
    wait(client, root+"/jobs/"+saved["job_id"])
    _, again = match(saved["revision_id"])
    assert initial == again


def test_scaffold_pin_preserves_independent_permutations_but_a_bound_port_cannot_swap():
    from markush import structure_locks
    from markush.workspace_proposals import evaluate

    formula = dict(core="NC([*:2])([*:8])O")
    rows = samples("NC(F)(Cl)O", "NC(Cl)(Br)O")
    base = dict(formula=formula, records=rows, history={}, protected=[])
    free = catalog(base)["auto"]
    groups = [dict(formula, assignments=free)]
    for atoms, expected in [([0, 1], free), ([1, 2], {})]:
        pins = [structure_locks.validate(dict(formula, atoms=atoms), formula)]
        assert catalog(dict(base, pins=pins))["auto"] == expected
        assert retry(formula, rows, groups, pins=pins)["auto"] == expected
        assert evaluate(formula, rows, pins=pins)[1] == expected
    # Constrain one of two pairs. Only the other pair can be folded.
    formula = dict(core="N([*:2])([*:3])CC([*:5])[*:6]")
    pins = [structure_locks.validate(dict(formula, atoms=[0, 1]), formula)]
    trial = catalog(dict(base, formula=formula, records=samples("FN(Cl)CC(Br)I"), pins=pins))
    assert not trial["auto"] and len(trial["families"][0]["options"]) == 2


def test_relabeling_an_independent_port_preserves_the_pair_only_with_a_proven_map():
    from markush.site_mapping import remap_terms

    before = dict(core="NC([*:2])([*:8])OC[*:5]")
    after = dict(core="[*:14]COC([*:2])([*:8])N")
    rows = samples("NC(F)(Cl)OCBr", "NC(Cl)(Br)OCF")
    _, pending = solve_rows(before, rows)
    original = {key: value["options"][-1] for key, value in pending.items()}
    prior = [dict(before, assignments=original)]
    trial = retry(after, rows, prior)
    mapping = {2: 2, 8: 8, 5: 14}
    assert {key: combo_key(parts) for key, parts in trial["auto"].items()} == {
        key: combo_key(remap_terms(parts, mapping)) for key, parts in original.items()}
    for core in ("[*:14]COC([*:1])([*:9])N", "[*:14]COC([*:8])([*:3])N"):
        fresh = retry(dict(core=core), rows, [])
        assert len(fresh["auto"]) == 2
        assert retry(dict(core=core), rows, prior)["auto"] == fresh["auto"]


def test_double_bond_port_can_recover_an_aromatic_ring_but_not_change_the_product():
    from markush.chemistry import normalize_markush_smiles, rebuild

    formula = dict(core=normalize_markush_smiles("[*:7]=C1C=CC=CN1[*:3]"))
    rows = samples("O=c1ccccn1C", "S=c1ccccn1C", "CCn1ccccc1=O", "O=c1ccn(C)cc1", "CCN1CCCCC1=O")
    automatic, pending = solve_rows(formula, rows)
    assert set(automatic) == {"a0", "a1", "a2"}
    assert set(pending) == {"a3", "a4"} and not any(p["options"] for p in pending.values())
    for row in rows[:3]:
        assert rebuild(formula["core"], automatic[row["id"]]) == row["key"]
    assert retry(formula, rows, [dict(formula, assignments=automatic)])["auto"] == automatic


@pytest.mark.parametrize("filename", ["HZX_146.csv", "colleague_projects/1_30.xlsx"])
def test_disconnected_ring_group_rematches_from_raw_batches(filename):
    from pathlib import Path
    from markush.chemistry import import_csv, normalize_markush_smiles, rebuild
    from markush.spreadsheet import import_xlsx

    root = Path(__file__).resolve().parents[1] / "datasets"
    reader = import_csv if filename.endswith(".csv") else import_xlsx
    rows = reader((root / filename).read_bytes(), retain_unspecified=True)
    # One of the independently generated series, with a two-ended bridge.
    core = normalize_markush_smiles("C#CC1=Cc2cnc([*:4])nc2N([*:3])C1=[*:2].CS(=O)(=O)N1CCC([*:1])CC1")
    automatic, _ = solve_rows(dict(core=core), rows)
    assert len(automatic) >= 10
    for row in rows:
        if row["id"] in automatic:
            assert rebuild(core, automatic[row["id"]]) == row["key"]
    subset = [row for row in rows if row["id"] in automatic]
    assert retry(dict(core=core), subset, [dict(core=core, assignments=automatic)])["auto"] == automatic
