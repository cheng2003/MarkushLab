"""Explicit whole-batch recuts, real preview tickets and drawing history, synthetic inputs only."""
from copy import deepcopy

import pytest
from markush.stage1_changes import Stage1Conflict

from markush import drawing_alternatives as comparison
from markush.chemistry import molecule, split_linked_r_values
from markush.linked_r_batch import hydrogen_cut_pairs
from markush.stage1_drawing import make_plan
from markush.stage1_mutations import combo_key
from markush.work import calculate
from tests.support.stage1_test_actions import core_edit
from tests.support.drawing_alternatives import drawing
from tests.support.stage_01 import project_client
from tests.support.stage1_drawing import save, setup, start
from tests.support.workflow import good, wait_job


CORE = "N#Cc1cc(Br)cc([*:23][*:42])c1"
ROWS = ("N#Cc1cc(Br)cc(CC)c1", "N#Cc1cc(Br)cc(NO)c1")
CSV = ("id,SMILES\nA,"+ROWS[0]+"\nB,"+ROWS[1]+"\n").encode()


def recut(args, option, **updates):
    request = args["body"].model_copy(update={"scope_option": option, **updates})
    return make_plan(args["batch"], args["previous"], args["records"], args["prior"], args["history"],
                     args["trial"], request, decisions=args["decisions"])


def verify_parts(assignments, option):
    for parts in assignments.values():
        values, _ = split_linked_r_values(parts)
        near, far = (molecule(values[k]) for k in ("R23", "R42"))
        if option == "direct":
            assert near.GetNumHeavyAtoms() == 0 and far.GetNumHeavyAtoms() == 2
        else:
            assert near.GetNumHeavyAtoms() == 2 and far.GetNumHeavyAtoms() == 0
            assert any(a.GetAtomicNum() == 1 and not a.GetIsotope() for a in far.GetAtoms())


@pytest.mark.parametrize("initial,second,existing", [("direct","terminal_h",False), ("terminal_h","direct",True)])
def test_choose_commit_reopen_switch_and_undo_the_whole_batch(project_client, initial, second, existing):
    client, root, _, path = setup(project_client, CSV)
    body, trial = start(client, root, path, core=CORE)
    regular = trial["auto"]
    assert set(regular) == {"A", "B"}
    if existing:
        original = save(client, path, body)
        body, trial = start(client, root, path, head=original, core=CORE)
    report = good(client.post(path+"/assist", json=body))
    assert report["preflight"]["extra_count"] == 2
    assert {o["key"] for o in report["alternatives"]} == {"direct","terminal_h"}
    request = dict(body, scope_option=initial)
    assert client.post(path+"/preview", json=dict(request, scope_option="fake")).status_code == 422
    assert client.post(path+"/preview", json=dict(request, assignments=regular)).status_code == 422
    result = good(client.post(path+"/preview", json=request))
    summary = result["strict"]
    assert summary["scope_option"] == initial and summary["scope_label"]
    assert summary["requires_confirmation"] and summary["risks"]
    assert summary["scope_complete"] and summary["extra_count"] == 0
    assert set(summary["manual_ids"]) == {"A","B"}
    assert set(summary["drawing_summary"]["batch_sources"]) == {"A","B"}
    ticket = dict(expected_head=body["expected_head"], preview_id=result["preview_id"], confirmed=False)
    assert client.post(path+"/apply", json=ticket).status_code == 409
    assert good(client.get(root))["project"]["head_id"] == body["expected_head"]
    revision = good(client.post(path+"/apply", json=dict(ticket, confirmed=True)))["revision_id"]
    assert client.post(path+"/preview", json=request).status_code == 409
    view = good(client.get(root+"/revisions/"+revision))
    first = view["revision"]["data"]
    verify_parts(first["groups"][0]["assignments"], initial)
    assert view["job"]["result"]["exact"] and not view["assignment_decisions"]
    changed = good(client.post(root+"/revisions", json=dict(first, title="更新标题", parent_id=revision)))
    wait_job(client, root, changed["job_id"])
    body, trial = start(client, root, path, changed["revision_id"], CORE)
    assert set(trial["undoable_ids"]) == {"A","B"} and not trial["auto"] and not trial["cut_ids"]
    family, = trial["families"]
    options = {o["scope_option"]:o for o in family["options"]}
    assert set(options) == {"conventional","direct","terminal_h"}
    assert set(options[initial]["suggested_ids"]) == {"A","B"}
    assert not options[second]["suggested_ids"] and options["conventional"]["assignments"] == regular
    assert client.post(path+"/preview", json=dict(body, scope_option=second)).status_code == 409
    selection = dict(family=family["key"], option=options[second]["key"], ids=["A","B"])
    newer = save(client, path, dict(body, selections=[selection]))
    verify_parts(good(client.get(root+"/revisions/"+newer))["revision"]["data"]["groups"][0]["assignments"], second)
    body, trial = start(client, root, path, newer, CORE)
    assert set(trial["undoable_ids"]) == {"A","B"}
    restored = save(client, path, dict(body, undo_ids=["A","B"]))
    view = good(client.get(root+"/revisions/"+restored))
    assert view["revision"]["data"]["groups"][0]["assignments"] == regular
    assert view["job"]["result"]["draft_scope"]["extra_count"] == 2
    _, trial = start(client, root, path, restored, CORE)
    assert trial["auto"] == regular and not trial["undoable_ids"]
    assert good(client.get(root+"/revisions/"+revision))["revision"]["data"] == first


def test_renumbering_transfers_both_the_choice_and_undo_cut_without_reteaching_a_released_row(project_client):
    client, root, _, path = setup(project_client, CSV)
    body, _ = start(client, root, path, core=CORE)
    revision = save(client, path, dict(body, scope_option="direct"))
    url = root+"/revisions/"+revision
    group, = good(client.get(url))["revision"]["data"]["groups"]
    # Occupy the former internal port 1 with a newly numbered R position.
    core = CORE.replace("[*:23][*:42]", "[*:1][*:9]")
    changed = good(core_edit(client, url+"/core", json=dict(group=group["name"], replacement=core)))
    previous = good(client.get(root+"/revisions/"+changed["revision_id"]))["revision"]["data"]["groups"][0]
    body, trial = start(client, root, path, changed["revision_id"], core)
    assert set(trial["undoable_ids"]) == {"A","B"}
    family, = trial["families"]
    options = {o["scope_option"]:o for o in family["options"]}
    assert "R1 " in options["direct"]["scope_label"] and "R9 " in options["terminal_h"]["scope_label"]
    assert set(options["direct"]["suggested_ids"]) == {"A","B"}
    partial = save(client, path, dict(body, undo_ids=["A"]))
    after = good(client.get(root+"/revisions/"+partial))
    assert after["job"]["result"]["exact"]
    group, = after["revision"]["data"]["groups"]
    assert group["assignments"]["B"] == previous["assignments"]["B"]
    assert combo_key(group["assignments"]["B"]) == combo_key(options["direct"]["assignments"]["B"])
    assert combo_key(group["assignments"]["A"]) == combo_key(options["conventional"]["assignments"]["A"])
    body, trial = start(client, root, path, partial, core)
    assert trial["auto_ids"] == ["A"] and trial["undoable_ids"] == ["B"]
    report = good(client.post(path+"/assist", json=body))
    assert [s["ids"] for s in report["selections"]] == [["B"]] and not report["alternatives"]
    assert client.post(path+"/preview", json=dict(body, undo_ids=["A"])).status_code == 409


def test_x_and_isotope_survive_a_recut_with_remaining_extras_and_ambiguous_redraw_stays_manual(project_client):
    sample = b"id,SMILES\nA,N#Cc1cc(Br)cc(C[13CH3])c1\nB,N#Cc1nc(Br)cc(NO)c1\n"
    client, root, _, path = setup(project_client, sample)
    core = "N#Cc1[cH:1]c(Br)cc([*:23][*:42])c1"
    choices = {"X1":["CH","N"]}
    body, trial = start(client, root, path, core=core, choices=choices)
    report = good(client.post(path+"/assist", json=body))
    assert report["preflight"]["extra_count"] == 6
    assert [o["extra_count"] for o in report["alternatives"]] == [2,2]
    revision = save(client, path, dict(body, scope_option="terminal_h"))
    view = good(client.get(root+"/revisions/"+revision))
    assigned = view["revision"]["data"]["groups"][0]["assignments"]
    verify_parts(assigned, "terminal_h")
    for key, parts in assigned.items():
        assert split_linked_r_values(parts)[1] == split_linked_r_values(trial["auto"][key])[1]
    assert any("[13C" in term for term in assigned["A"])
    assert view["job"]["result"]["exact"] and view["job"]["result"]["draft_scope"]["extra_count"] == 2
    body, trial = start(client, root, path, revision, core.replace("(Br)", "([*:5])"), choices)
    assert "A" not in trial["auto_ids"] and not trial["undoable_ids"]
    assert client.post(path+"/preview", json=dict(body, scope_option="direct")).status_code == 409
    assert good(client.get(root))["project"]["head_id"] == revision


@pytest.mark.parametrize("guard", ["excluded","lock","manual","history","protected","limit","old_cut","no_extra"])
def test_an_option_name_is_never_authority_to_overwrite_a_row(guard):
    args = drawing(CORE, ROWS)
    updates = {}
    if guard == "excluded":
        updates["excluded_ids"] = ["K1"]
    elif guard == "lock":
        updates["lock"] = True
    elif guard == "manual":
        updates["selections"] = [dict(family="synthetic",option="direct",ids=["K0"])]
    elif guard == "history":
        args["history"]["K0"] = {"excluded_drawings":["different"]}
    elif guard == "protected":
        args["decisions"] = [{"id":"K1", "kind":"lock"}]
    elif guard in ("limit", "old_cut"):
        old = args["baseline"] if guard == "limit" else recut(args, "terminal_h")
        args.update(previous=old["rules"], prior=old["outcome"])
        if guard == "limit":
            group, = args["previous"]["groups"]
            group["combinations"] = list(group["assignments"].values())
    else:
        args = drawing(CORE, (ROWS[0], ROWS[0].replace("(CC)", "(CO)")))
    before = deepcopy(args)
    with pytest.raises(Stage1Conflict) as exc:
        recut(args, "direct", **updates)
    assert "无法安全采用该切法" in exc.value.detail
    assert before == args


def test_chlorine_is_not_a_terminal_h_and_does_not_disable_an_unrelated_direct_cut():
    args = drawing(CORE, (ROWS[0],ROWS[1].replace("(NO)", "(NCl)")))
    with pytest.raises(Stage1Conflict) as exc:
        recut(args, "terminal_h")
    assert "无法安全采用该切法" in exc.value.detail
    verify_parts(recut(args, "direct")["rules"]["groups"][0]["assignments"], "direct")


def test_an_option_must_be_recomputed_even_after_an_earlier_success(monkeypatch):
    args = drawing(CORE, ROWS)
    before = deepcopy(args)
    assert len(comparison.scope_options(**args)) == 2
    monkeypatch.setattr(comparison, "skip_linker", lambda *a: ("[*:23]-[*:1]", "O[*:1]"))
    with pytest.raises(Stage1Conflict) as exc:
        recut(args, "direct")
    assert "无法安全采用该切法" in exc.value.detail
    assert args == before


def test_keep_the_saved_formula_name_and_traversal_when_the_same_drawing_is_reopened():
    args = drawing(CORE, ROWS)
    old = args["baseline"]["rules"]
    group, = old["groups"]
    group.update(name="原有名称", core="Brc1cc(C#N)cc([*:23][*:42])c1")
    args.update(previous=old, prior=calculate(args["records"], old, [], lambda _:None))
    assert args["prior"]["exact"]
    candidate = recut(args, "direct")
    saved, = candidate["rules"]["groups"]
    assert saved["name"] == group["name"] and saved["core"] == group["core"]
    assert all(old["before"]["name"] == saved["name"] for old in candidate["teaching"].values())


@pytest.mark.parametrize("option", ["direct", "terminal_h"])
def test_rebuilding_the_right_molecule_with_the_wrong_site_is_rejected(monkeypatch, option):
    args = drawing(CORE, ROWS)

    def inner_h(tail, edge):
        anchor, = [a for a in tail.GetAtoms() if not a.GetAtomicNum()]
        first = anchor.GetNeighbors()[0]
        return next(hydrogen_cut_pairs(tail, edge, [first.GetIdx()]))

    if option == "direct":
        monkeypatch.setattr(comparison, "skip_linker", comparison._terminal_h)
    else:
        monkeypatch.setattr(comparison, "_terminal_h", inner_h)
    with pytest.raises(Stage1Conflict) as exc:
        recut(args, option)
    assert "无法安全采用该切法" in exc.value.detail
