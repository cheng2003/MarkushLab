"""Offline acceptance checks on small synthetic, fully specified series."""
from io import BytesIO

import pytest
from docx import Document
from markush.workspace_refine import refinements
from tests.support.missing_site import drawing, CORE, BATCH
from tests.support.workspace_compare import comparison
from tests.support.workspace_review import save_first
from tests.support.workspace_v2 import lab, post, wait


def test_partial_gains_preserve_outlier_and_two_steps_keep_existing_assignments():
    trial, records = drawing(CORE, (*BATCH, "COc1ncc(Cl)c(Br)c1", "F/C=C/F"))
    steps = refinements(trial, records)
    assert [s["after"] for s in steps] == [3,4]
    assert [s["recovered_ids"] for s in steps] == [["M1","M2"],["M3"]]
    assert steps[-1]["remaining"] == ["M4"]
    assert not refinements({**trial,"protected_ids":["M0"]},records)
    assert not refinements(trial,records,seconds=0)


@pytest.mark.parametrize("operation",["link","length"])
def test_macrocyclic_path_keeps_both_connections_and_persistent_lock(lab, operation):
    sample="ID,SMILES\nA,O=C1NCCCCOCCCCCC1\nB,O=C1NCCCOCCCCCC1\n"
    client,root,url,body,view = comparison(lab,sample,1)
    ring = view["views"][0]["rings"][0]
    path = [9,10,11,12]
    test = dict(body,lock=ring,operation=operation,selected=path)
    assert not post(client,url+"/try",json=test)["proposals"]
    assert not post(client,url+"/try",json=dict(test,bridge=path[:-1]))["proposals"]
    result = post(client,url+"/try",json=dict(test,bridge=path))
    option, = result["proposals"]
    assert option["matched"] == ["A","B"] and option["pins"]
    sent = post(client,url.removesuffix("/representatives")+"/drawing",json={
        "expected_head":None,"pins":option["pins"],"core":option["group"]["core"]})
    task = wait(client,root+"/jobs/"+sent["job_id"])
    assert task["pins"] and len(task["auto"])==2


def test_observed_substitution_count_preserves_specific_sites_and_subset_export(lab):
    client,root,_=lab
    base=save_first(client,root,"ID,SMILES\nA,COc1ncccc1\nB,COc1ncc(C)cc1\nC,COc1ncc(C)c(C)c1\n",
                    "COc1ncc([*:1])c([*:2])c1")
    url=base+"/workspace/manuscript"
    view=client.get(url).json()
    counted, = [b for b in view["blocks"] if b.get("multiplicity")]
    assert counted["multiplicity"]=={"2":0,"3":1,"4":2} and "(R)ₘ" in counted["text"]
    assert counted["columns"]==[c["key"] for c in view["variables"]]
    for keys in (counted["columns"],counted["columns"][:1]):
        reply=client.post(url+"/word",json=dict(digest=view["digest"],sections=["actual","preferred"],variables=keys))
        assert reply.status_code==200, reply.text[:400]
        text="".join(p.text for p in Document(BytesIO(reply.content)).paragraphs)
        assert text.count("(R)ₘ")==int(len(keys)==2)


def test_explicit_manual_review_is_bound_to_text_serial(lab):
    client,root,_=lab
    base=save_first(client,root,"ID,SMILES\n1,COc1ccc(F)cc1\n2,CCOc1ccc(F)cc1\n")
    url=base+"/workspace/manuscript"
    view=client.get(url).json()
    block=view["blocks"][0]
    changed=post(client,url+"/edit",json=dict(digest=view["digest"],key=block["key"],action="write",
                                            text="人工草稿"+block["text"]))
    data=client.get(base).json()
    assert data["manuscript"]==dict(serial=changed["serial"],edits=1)
    req=dict(expected_result_digest=data["stage1_assessment"]["current"]["result_digest"])
    assert client.post(base+"/review",json=req).status_code==409
    req["acknowledge_differences"]=True
    assert client.post(base+"/review",json=dict(req,manuscript_serial=view["serial"])).status_code==409
    assert post(client,base+"/review",json=dict(req,manuscript_serial=changed["serial"]))["ok"]
