"""Element-only first-drawing hypotheses must survive the regular assignment and scope checks."""
from copy import deepcopy

import pytest

from markush import stage1_candidates as candidates
from markush.chemistry import core_site_labels, normalize_markush_smiles, rebuild
from markush.contracts import DrawingPreview
from markush.stage1_drawing import catalog, trial_plan
from markush.stage1_mutations import combo_key
from tests.support.missing_site import drawing
from tests.support.stage_01 import project_client
from tests.support.stage1_drawing import setup, start
from tests.support.workflow import good


CORE = "N#Cc1cc(Cl)cc([*:1])c1"
ROWS = ("N#Cc1cc(Cl)cc(OC)c1", "N#Cc1nc(Cl)cc(Br)c1")


@pytest.mark.parametrize("core,rows,expected", [
    (CORE, ROWS, "N#Cc1[cH:1]c(Cl)cc([*:1])c1"),
    ("N#Cc1nc(Cl)cc([*:4])c1", ROWS[::-1], "N#Cc1[n:1]c(Cl)cc([*:4])c1"),
    ("O=C(NCC)c1cc(F)c([环A])cc1", ("O=C(NCC)c1cc(F)c(Br)cc1", "O=C(NCC)c1nc(F)c(Cl)cc1"),
     "O=C(NCC)c1[cH:1]c(F)c([环A])cc1"),
    ("N#Cc1cc([*:3])c(Cl)c([*:8])c1F", ("N#Cc1cc(C)c(Cl)c(Br)c1F", "N#Cc1nc(F)c(Cl)c(Br)c1F"),
     "N#Cc1[cH:1]c([*:3])c(Cl)c([*:8])c1F"),
    ("COc1cc(F)c([*:5])cc1", ("COc1cc(F)ccc1", "COc1nc(F)c(Br)cc1"), "COc1[cH:1]c(F)c([*:5])cc1"),
    ("C1N[C@H]2CC[C@@H]1[C@@H]2c1cc(Cl)c([*:3])cc1",
     ("C1N[C@H]2CC[C@@H]1[C@@H]2c1cc(Cl)c(F)cc1", "C1N[C@H]2CC[C@@H]1[C@@H]2c1nc(Cl)c(C)cc1"),
     "C1N[C@H]2CC[C@@H]1[C@@H]2c1[cH:1]c(Cl)c([*:3])cc1"),
    ("CC/C=C/c1cc(OC)c([*:7])cc1", ("CC/C=C/c1cc(OC)c(Cl)cc1", "CC/C=C/c1nc(OC)c(Br)cc1"),
     "CC/C=C/c1[cH:1]c(OC)c([*:7])cc1"),
    ("O=C(N)c1ccc([*:2])o1", ("O=C(N)c1ccc(Cl)o1", "O=C(N)c1ccc(Br)s1"), "O=C(N)c1ccc([*:2])[o:1]1"),
    ("Cc1sc2cc([*:4])ccc2c1", ("Cc1sc2cc(F)ccc2c1", "Cc1oc2cc(Cl)ccc2c1"), "Cc1[s:1]c2cc([*:4])ccc2c1"),
    ("COc1ncc([*:5])cc1", ("COc1ncc(F)cc1", "CSc1ncc(Br)cc1"), "C[O:1]c1ncc([*:5])cc1"),
])
def test_single_atom_preserves_numbered_values_and_requires_unique_projection(core, rows, expected):
    trial, records = drawing(core, rows)
    snapshot = deepcopy((trial, records))
    hint = candidates.suggest_missing_site(trial, records)
    assert (trial, records) == snapshot
    assert hint["kind"] == "atom" and hint["label"] == "X1" and hint["x_sites"] == 1
    assert hint["after"] == 2 and hint["recovered_ids"] == ["M1"]
    assert hint["core"] == normalize_markush_smiles(expected)
    assert core_site_labels(hint["core"]) == core_site_labels(trial["core"])
    formula = {k:hint[k] for k in ("core", "x_sites", "atom_choices")}
    retry = catalog(dict(records=records, formula=formula, protected=[], history={}))
    assert not retry["pending"] and not retry["families"]
    assert combo_key(trial["auto"]["M0"]) == combo_key(p for p in retry["auto"]["M0"] if not p.startswith("X1="))
    for record in records:
        assert rebuild(formula["core"], retry["auto"][record["id"]], x_sites=1,
                       atom_choices=hint["atom_choices"]) == record["key"]
    plan = trial_plan("test", None, records, None, {}, [], retry, DrawingPreview(job_id="probe", expected_head=None))
    assert plan["summary"]["checks"]["assignments"] and not plan["outcome"]["validation"]["issues"]


@pytest.mark.parametrize("core,rows", [
    (CORE, (ROWS[1], "N#Cc1nc(Cl)cc(O)c1")),  # no matched original
    (CORE, (*ROWS, "N#Cc1cc(Cl)nc(F)c1")),  # incompatible N locations
    (CORE, (ROWS[0], "N#Cc1nc(Cl)nc(Br)c1")),  # two changes
    (CORE, (ROWS[0], "N#Cc1nc(Cl)c(F)c(Br)c1")),  # change and new port
    (CORE, (ROWS[0], "N#Cc1[15n]c(Cl)cc(Br)c1")),
    (CORE, (ROWS[0], "N#Cc1[n+](C)c(Cl)cc(Br)c1")),
    (CORE.replace("[*:1]", "[X1]"), ROWS),
    ("COc1ccc([*:5])cc1", ("COc1ccc(F)cc1", "COc1ncc(Br)cc1")),  # old X can map to two atoms
    ("COc1nc(F)c([*:5])cc1", ("COc1nc(F)c(Br)cc1", "COc1c([2H])c(F)c(Br)cc1")),
    ("COc1ncc([*:5])cc1", ("COc1ncc(F)cc1", "CS(=O)(=O)c1ncc(Br)cc1")),
    ("CC/C=C/c1cc(OC)c([*:7])cc1", ("CC/C=C/c1cc(OC)c(Cl)cc1", r"CC/C=C\c1nc(OC)c(Br)cc1")),
    ("CC[C@@H](F)c1cc(OC)c([*:7])cc1", ("CC[C@@H](F)c1cc(OC)c(Cl)cc1", "CC[C@H](F)c1nc(OC)c(Br)cc1")),
])
def test_no_element_shortcut_when_unknown_or_unsafe(core, rows):
    assert candidates.suggest_missing_site(*drawing(core, rows)) is None


def test_do_not_prioritize_one_new_port_over_an_equally_valid_element_change():
    core = "COc1ncc([*:5])cc1"
    rows = ("COc1ncc(F)cc1", "COc1ncc(-c2cnc(SC)cc2)cc1Cl")
    trial, records = drawing(core, rows)
    for group in (dict(core="COc1ncc([*:5])cc1[*:1]"),
                  dict(core="C[O:1]c1ncc([*:5])cc1", x_sites=1, atom_choices={"X1":["O", "S"]})):
        solved, pending = candidates.solve_rows(group, records)
        assert len(solved) == 2 and not pending
    assert candidates.suggest_missing_site(trial, records) is None
    # A third input can distinguish either explanation, independently of row order.
    for extra, label in (("CSc1ncc(Br)cc1", "X1"), ("COc1ncc(Br)cc1Cl", "R1")):
        for targets in ((*rows, extra), (extra, *rows)):
            hint = candidates.suggest_missing_site(*drawing(core, targets))
            assert hint["label"] == label and hint["after"] == 3


def test_partial_atom_trace_and_late_work_never_count_as_unique(monkeypatch):
    trial, rows = drawing(CORE, ROWS)
    with monkeypatch.context() as patch:
        patch.setattr(candidates, "input_assignment_trace", lambda *_: {"status":"rebuild_failed"})
        assert candidates.suggest_missing_site(trial, rows) is None
    with monkeypatch.context() as patch:
        start_time = candidates.monotonic()
        times = iter([start_time, start_time, start_time + 4])
        patch.setattr(candidates, "monotonic", lambda: next(times))
        assert candidates.suggest_missing_site(trial, rows) is None


def test_x_trial_must_pass_the_normal_api_and_still_report_extra_combinations(project_client):
    data = f"id,SMILES\nA,{ROWS[0]}\nB,{ROWS[1]}\n"
    client, root, _, path = setup(project_client, data.encode())
    body, _ = start(client, root, path, core=CORE)
    hint = good(client.post(path+"/assist", json=body))["missing_site"]
    assert hint["atom_choices"] == {"X1":["CH", "N"]}
    retry, result = start(client, root, path, core=hint["core"], choices=hint["atom_choices"])
    assert result["auto_ids"] == ["A", "B"] and not result["pending"]
    report = good(client.post(path+"/assist", json=retry))
    assert not report.get("missing_site") and not report.get("preview_id")
    assert report["preflight"]["scope_complete"] and report["preflight"]["extra_count"] == 2
    assert not good(client.get(root))["project"]["head_id"]
