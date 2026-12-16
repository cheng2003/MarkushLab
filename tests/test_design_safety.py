import pytest

from markush import workbuddy_sdk
from markush.backup import backup, restore
from markush.chemistry import import_csv, molecule
from markush.formula_design import merge_groups
from markush.site_mapping import site_map
from markush.storage import Store, enqueue
from markush.total_formula import fit_explicit_layout, propose_total_formula, reference_alignment
from time import monotonic


def rows_for(molecules):
    return import_csv(("id,SMILES\n"+"".join(f"s{i},{s}\n" for i, s in enumerate(molecules))).encode())


def test_free_choice_of_orientation_cannot_prove_a_unique_attachment():
    rows = rows_for([x+"c1ccc("+y+")cc1" for x in ("F","Cl") for y in ("I","Br")])
    result = propose_total_formula(rows)
    assert result["check"]["verified"] == 4
    assert not result["summary"]["clean"]
    assert set(result["alignment"]["review_ids"]) == {r["id"] for r in rows}
    assert not any(opt["summary"]["clean"] for opt in result["designs"])


def test_unchanged_group_cannot_inherit_alignment_from_other_merges():
    rows = rows_for(["Clc1ccc(Cc2ccccn2)cc1","Clc1cnc(Cc2ccccc2)cc1"]+
                    [x+"c1ccc(C(=O)N2CCCC"+y+"CCCCCC2)cc1" for y in ("O","N") for x in ("F","Cl","Br")])
    mols = [molecule(r["key"]) for r in rows[:2]]
    deadline = monotonic()+15
    alignment = reference_alignment(rows[:2], mols, deadline)
    original, original_check = fit_explicit_layout(rows[:2], mols, molecule("c1ccccc1.c1ccncc1"), deadline, alignment)
    assert original_check["review_ids"]
    groups = [original]+[dict(name=r["id"], core=r["key"], assignments={r["id"]:[]}) for r in rows[2:]]
    merged = merge_groups(rows, groups, deadline, False, True, {"topology":{}})
    assert merged and merged["summary"]["verified"] == 8
    assert merged["alignment"]["status"] != "consistent" and not merged["summary"]["clean"]
    assert set(original_check["review_ids"]) <= set(merged["alignment"]["unassessed_ids"])


def test_cxsmiles_bounds_are_part_of_chain_mapping_proof():
    group = {"core":"N#Cc1ccc([*:1]Oc2ccccn2)cc1 |$;;;;;;C0-C2;;;;;;;;;$|"}
    new = {"core":group["core"].replace("[*:1]","[*:42]")}
    assert site_map(group, new)[1] == 42
    for bounds in ("C0-C3", "C1-C2", "L1"):
        changed = {"core":new["core"].replace("C0-C2",bounds)}
        assert site_map(group, changed, allow_linked=True) is None


def test_timeout_recovery_requires_independent_unambiguous_projection():
    from markush.formula_design import check_ownership

    rows = rows_for(["Fc1ccncc1", "Clc1ccncc1"])
    group = {"core":"[*:1]c1ccncc1", "name":"sample", "assignments":{"s0":["F[*:1]"], "s1":["Cl[*:1]"]}}
    alignment = dict(status="incomplete", review_ids=[], unassessed_ids=["s1"])
    assert check_ownership(rows, group, alignment)["status"] == "incomplete"
    provisional = {**alignment, "provisional_ids":["s1"]}
    assert check_ownership(rows, group, provisional)["status"] == "consistent"
    group["assignments"]["s1"] = ["F[*:1]"]
    assert check_ownership(rows, group, provisional)["review_ids"] == ["s1"]


def test_authorization_can_expire_while_runner_initializes(monkeypatch):
    class Runner:
        def initialize(self, _):
            self.started = True

        def exchange(self, *_):
            pytest.fail("revoked task must not reach the provider")

    runner = Runner()
    task = workbuddy_sdk.TaskSession.__new__(workbuddy_sdk.TaskSession)
    task.runner, task.profile, task.turn, task.prepared = runner, "layout", 0, False
    with pytest.raises(workbuddy_sdk.WorkBuddySDKError, match="停止发送"):
        task.request("synthetic",None,monotonic()+3,before_send=lambda: not runner.started)


def test_restoring_backup_never_replays_an_ai_consent(tmp_path):
    store = Store(tmp_path/"source")
    store.initialize()
    with store.connection(write=True) as db:
        db.execute("INSERT INTO projects(id,name,description,created) VALUES ('p','test','',1)")
        for kind in ("total_formula_assisted","linked_chain_ai","upper_layering","pdf_ai_ocr","total_formula"):
            enqueue(db,"p",kind,"v",{},kind)
        db.execute("UPDATE jobs SET status='running' WHERE kind<>'linked_chain_ai'")
    archive = backup(store,tmp_path/"archive.zip")
    restore(tmp_path/"restored",archive)
    with Store(tmp_path/"restored").connection() as db:
        jobs = {r["kind"]:r["status"] for r in db.execute("SELECT kind,status FROM jobs")}
    assert jobs.pop("total_formula") == "queued"
    assert len(jobs)==4 and set(jobs.values()) == {"failed"}
