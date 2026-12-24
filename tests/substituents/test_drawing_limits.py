"""One preflight, two deliberate and immutable scope choices."""
from io import BytesIO

import pytest
from docx import Document

from tests.support.stage_01 import project_client
from tests.support.stage1_drawing import setup, start
from tests.support.workflow import good


DATA = b"id,SMILES\nA,Fc1nc(Br)cc(OC)c1\nB,Fc1nc(Cl)cc(OCC)c1\nC,Fc1nc(I)cc(OCCC)c1\n"
CORE = "Fc1nc([*:12])cc([*:9])c1"


@pytest.mark.parametrize("limited", [True, False])
def test_drawing_can_commit_same_positions_with_or_without_limits(project_client, limited):
    client,root,_,path = setup(project_client,DATA)
    body,trial = start(client,root,path,core=CORE)
    assert set(trial["auto_ids"])==set("ABC")
    preview = good(client.post(path+"/preview",json=body))
    assert preview["strict"]["extra_count"]==6
    option = preview["limited"]
    assert option["requires_confirmation"] and option["extra_count"]==0
    assert option["original_extras"]==6 and option["original_complete"]
    paragraphs = [p["text"] for p in option["limit_paragraphs"]]
    assert paragraphs and not good(client.get(root))["versions"]
    apply = dict(expected_head=None,preview_id=preview["preview_id"],confirmed=True)
    if limited:
        apply["choice"]="limited"
    assert client.post(path+"/apply",json=dict(apply,confirmed=False)).status_code==409
    saved = good(client.post(path+"/apply",json=apply))
    assert good(client.post(path+"/apply",json=apply))==saved
    assert client.post(path+"/apply",json=dict(apply,choice="strict" if limited else "limited")).status_code==409
    url = root+"/revisions/"+saved["revision_id"]
    detail = good(client.get(url))
    result = detail["job"]["result"]
    assert len(good(client.get(root))["versions"])==1
    assert set(result["verified_ids"])==set("ABC")
    assert result["draft_scope"]["complete"]
    assert result["draft_scope"]["extra_count"]==(0 if limited else 6)
    assert result["validation"]["status"]==("verified" if limited else "expanded")
    assert bool(detail["revision"]["data"]["write_combination_limits"])==limited
    word = client.get(url+"/word")
    assert word.status_code==200
    text = "\n".join(p.text for p in Document(BytesIO(word.content)).paragraphs)
    for line in paragraphs:
        assert (line in text)==limited


def test_first_drawing_no_implied_consent_for_a_subset(project_client):
    client,root,_,path = setup(project_client,DATA)
    body,_ = start(client,root,path,core=CORE)
    preview = good(client.post(path+"/preview",json=dict(body,excluded_ids=["B"])))
    assert "limited" not in preview
    token = dict(expected_head=None,preview_id=preview["preview_id"],choice="limited",confirmed=True)
    assert client.post(path+"/apply",json=token).status_code==409
    assert not good(client.get(root))["versions"]
