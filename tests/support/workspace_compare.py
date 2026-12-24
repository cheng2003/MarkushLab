"""Shared workspace compare fixtures and assertions."""
from tests.support.workspace_v2 import lab, post, upload


SAMPLES = """ID,SMILES
1,COc1ccc(F)cc1
10,CCOc1ccc(F)cc1
11,COc1cnc(F)cc1
20,CCOc1cnc(F)cc1
30,COc1ccc(F)cc1
40,bad_smiles
"""


def comparison(lab, sample=SAMPLES, size=3):
    client, root, _ = lab
    base = root+"/batches/"+upload(client, root, sample).json()["batch_id"]
    url = base+"/representatives"
    body = {"lines": list(range(2, 2+size)), "expected_head": None}
    scene = post(client, url+"/align", json=body)
    return client, root, url, {**body, "basis": scene["basis"]}, scene
