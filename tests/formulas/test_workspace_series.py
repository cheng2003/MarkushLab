"""Representative design is a read-only proposal until the regular drawing confirmation."""
import pytest
from rdkit import Chem

from markush.chemistry import molecule, rebuild
from markush.workspace_boundaries import boundaries
from markush.workspace_compare import Experiment, Selection, align, recommend
from markush.workspace_proposals import experiment
from markush.workspace_series import extend
from tests.support.workspace_v2 import lab, post, wait
from tests.support.workspace_compare import comparison
from tests.support.workspace_review import apply


SERIES = """ID,SMILES
01,COc1cc(F)nc(C=O)c1
02,CCOc1cc(F)nc(C=O)c1
03,COc1c(C)c(F)nc(C=O)c1
04,COc1cc(F)cc(C=S)c1
05,CCCC
06,bad
"""


def test_steps_require_joint_changes_and_rebuild_every_gained_id(lab):
    client,root,url,body,scene = comparison(lab, SERIES, 1)
    pick = [a["i"] for a in scene["views"][0]["atoms"] if a["h"]!=3]
    payload = dict(body, selected=pick, operation="extend")
    result = post(client,url+"/try",json=payload)
    best, prior, base = result["proposals"]
    assert result["invalid"]==[7] and [r["id"] for r in best["unresolved"]]==["05"]
    assert best["parent"]==prior["id"] and prior["parent"]==base["id"]
    assert set(base["matched"])=={"01","02"} and prior["gained"]==["03"] and best["gained"]==["04"]
    assert len(best["x_atoms"])==2 and not best["lost"] and best["seed"]==pick
    assert best["group"]["atom_choices"]=={"X1":["CH","N"],"X2":["O","S"]}
    for p in result["proposals"]:
        assert len(p["matched"])+len(p["ambiguous"])+len(p["unresolved"])+len(result["invalid"])==6
    path = url.removesuffix("/representatives")+"/drawing"
    task = post(client,path,json=dict(expected_head=None,core=best["group"]["core"],
                                       atom_choices=best["group"]["atom_choices"]))
    proof = wait(client,root+"/jobs/"+task["job_id"])
    records = client.get(root+"/workspace").json()["batch"]["records"]
    assert set(proof["auto"])==set(best["matched"])
    for row in records[:4]:
        assert rebuild(best["group"]["core"],proof["auto"][row["id"]],x_sites=2,
                       atom_choices=best["group"]["atom_choices"])==row["key"]
    skip = [prior["moves"][0]["atom"]]
    again = post(client,url+"/try",json=dict(payload,omit=skip))
    assert set(again["proposals"][0]["matched"])=={"01","02","04"}
    assert all(m["atom"] not in skip for p in again["proposals"] for m in p.get("moves",[]))
    assert not client.get(root).json()["versions"]
    for bad in [[1000], [999], skip*2]:
        assert client.post(url+"/try",json=dict(payload,omit=bad)).status_code>=400


def test_selection_cannot_bypass_intermediate_lock(lab):
    client,root,url,body,scene = comparison(lab,SERIES,1)
    first = scene["views"][0]
    ring = first["rings"][0]
    idx = next(a["i"] for a in first["atoms"] if a["symbol"]=="N")
    selected = [a["i"] for a in first["atoms"] if a["h"]!=3]
    args = dict(body,selected=selected,lock=ring,operation="extend")
    strict = post(client,url+"/try",json=args)
    assert all(p["pins"] and "04" not in p["matched"] and "03" not in p["matched"] for p in strict["proposals"])
    relaxed = post(client,url+"/try",json=dict(args,flexible=[idx]))
    best = relaxed["proposals"][0]
    assert best["pins"] and "04" in best["matched"] and "03" not in best["matched"]
    assert len(best["pins"][0]["atoms"])==len(ring)
    assert not client.get(root).json()["versions"]


def test_locked_assignment_is_reported_separately_and_never_released(lab):
    from tests.support.workspace_assignments import setup
    client,root,_=lab
    base,target=setup(client,root)
    url=base+"/workspace/assignments"
    choice=post(client,url,json=target)["choices"][0]
    data=dict(**target,action=choice["id"],lock=True,lines=[choice["rows"][0]["line"]])
    head=apply(client,base,post(client,url+"/preview",json=data))
    state=client.get(root+"/workspace").json()
    api=root+"/batches/"+state["batch"]["id"]+"/representatives"
    body=dict(lines=[2,3],expected_head=head)
    scene=post(client,api+"/align",json=body)
    result=post(client,api+"/try",json=dict(body,basis=scene["basis"]))
    assert result["proposals"] and all("03" in o["held"] and "03" not in o["ready_ids"] for o in result["proposals"])
    assert client.get(root).json()["project"]["head_id"]==head


@pytest.mark.parametrize("key", ["CCOc1ccccc1F","CCOc1ccc2ccccc2c1","CCC(=O)NCC","COC#CCF"])
def test_invalid_boundary_has_a_reversible_single_bond_alternative(key):
    mol=molecule(key)
    edge=next(b for b in mol.GetBonds() if b.IsInRing() or b.GetBondType()!=Chem.BondType.SINGLE)
    pick=set(range(mol.GetNumAtoms()))-{edge.GetEndAtomIdx()}
    result=boundaries(mol,pick,[0])
    assert result["blocked"] and result["options"]
    for option in result["options"]:
        assert 0 in option["selected"] and molecule(option["core"]) is not None
        assert all(not mol.GetBondBetweenAtoms(a,b).IsInRing() and
                   mol.GetBondBetweenAtoms(a,b).GetBondType()==Chem.BondType.SINGLE for a,b in option["cuts"])
    assert not boundaries(mol,pick,range(mol.GetNumAtoms()))["options"]


def test_source_mapping_and_overlap_fail_closed():
    mol=molecule("COc1cc(F)nc(C=O)c1")
    with pytest.raises(ValueError,match="重叠"):
        extend(mol,set(range(1,mol.GetNumAtoms())),{("X",3),("R",3)})
    with pytest.raises(ValueError,match="位置"):
        extend(mol,set(range(1,mol.GetNumAtoms())),{("X",0)})


def test_suggest_respects_selected_bridge_and_rejects_an_unapproved_ring_cut(lab):
    sample="ID,SMILES\nA,O=C1NCCCCOCCCCCC1\nB,O=C1NCCCOCCCCCC1\n"
    client,root,url,body,scene=comparison(lab,sample,1)
    ring=scene["views"][0]["rings"][0]
    request=dict(body,selected=[9,10,11,12],lock=ring)
    strict=post(client,url+"/try",json=request)
    assert not any(o["operation"] in ("link","length") for o in strict["proposals"])
    approved=post(client,url+"/try",json=dict(request,bridge=request["selected"]))
    assert any(o["pins"] and len(o["matched"])==2 and o["operation"]=="link" for o in approved["proposals"])
    assert not client.get(root).json()["versions"]


def test_saved_core_lock_excludes_conflicts_from_later_suggestions(lab):
    client,root,url,body,scene=comparison(lab,SERIES,1)
    first=scene["views"][0]
    keep=[a["i"] for a in first["atoms"] if a["h"]!=3]
    initial=post(client,url+"/try",json=dict(body,selected=keep,operation="keep",lock=first["rings"][0]))
    chosen,=initial["proposals"]
    path=url.removesuffix("/representatives")+"/drawing"
    sent=post(client,path,json=dict(expected_head=None,core=chosen["group"]["core"],pins=chosen["pins"]))
    wait(client,root+"/jobs/"+sent["job_id"])
    preview=post(client,path+"/preview",json=dict(expected_head=None,job_id=sent["job_id"]))
    saved=post(client,path+"/apply",json=dict(expected_head=None,preview_id=preview["preview_id"],confirmed=True))
    head=saved["revision_id"]
    info=client.get(root+"/revisions/"+head).json()
    assert info["structure_locks"]
    next_sel=dict(lines=body["lines"],expected_head=head)
    view=post(client,url+"/align",json=next_sel)
    nitrogen=next(a["i"] for a in first["atoms"] if a["symbol"]=="N")
    result=post(client,url+"/try",json=dict(next_sel,basis=view["basis"],selected=[nitrogen],operation="atom"))
    assert "01" in result["locked_ids"]
    assert not result["proposals"] and "骨架锁" in result["rejected"][0]["conflict"]
    assert client.get(root+"/revisions/"+head).json()["structure_locks"]==info["structure_locks"]
    assert client.get(root).json()["project"]["head_id"]==head


def test_reviewed_draft_can_still_compare_without_exposing_an_apply_action(lab):
    from tests.support.workspace_review import save_first
    client,root,_=lab
    initial=save_first(client,root)
    locked=post(client,initial+"/assignment-decisions",json=dict(action="lock",lines=[2]))
    head=locked["revision_id"]
    base=root+"/revisions/"+head
    post(client,base+"/review",json=dict(note="review",acknowledge_differences=True))
    before=client.get(base).json()
    batch=client.get(root+"/workspace").json()["batch"]
    url=root+"/batches/"+batch["id"]+"/representatives"
    body=dict(lines=[2,3],expected_head=head)
    view=post(client,url+"/align",json=body)
    result=post(client,url+"/try",json=dict(body,basis=view["basis"]))
    assert "已审核" in result["read_only"] and result["proposals"]
    for option in result["proposals"]:
        assert not option["ready_ids"] and not option["review_ids"]
        assert batch["records"][0]["id"] in option["held"]
    after=client.get(base).json()
    assert before["revision"]==after["revision"] and after["revision"]["reviewed_at"]
    assert before["assignment_decisions"]==after["assignment_decisions"]
    assert client.get(root).json()["project"]["head_id"]==head


def test_recommendations_distinguish_duplicate_structures_and_keep_every_line():
    from markush.chem_input import import_csv
    rows=import_csv((SERIES+"07,COc1cc(F)nc(C=O)c1\n").encode())
    points=recommend(rows,10)
    assert len(points)==5 and next(p for p in points if p["line"]==2)["copies"]==2
    assert any("末端双键硫" in p["features"] for p in points)
    selection=Selection(lines=[2,3,4],expected_head=None)
    scene,mols,maps=align(rows,selection)
    assert scene["views"][1]["description"] and scene["views"][2]["description"]
    body=Experiment(**selection.model_dump(),basis=scene["basis"])
    limited=experiment(rows,body,scene,mols,maps,lambda:False,budget=0)
    assert limited["limited"] and not limited["proposals"] and limited["invalid"]==[7]
