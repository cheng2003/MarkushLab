"""Shared workspace writing fixtures and assertions."""
from tests.support.workspace_v2 import post, upload, wait


def fixed(client, root):
    molecules = ["Fc1ccc(OC)cc1", "Clc1ccc(OC)cc1", "Brc1ccc(OC)cc1", "CCO"]
    text = "ID,SMILES\n"+"".join(f"S{i},{mol}\n" for i,mol in enumerate(molecules))
    batch = upload(client,root,text).json()["batch_id"]
    groups = [dict(name=f"group-{i}",core=mol,assignments={f"S{i}":[]}) for i,mol in enumerate(molecules)]
    saved = post(client, root+"/revisions", json=dict(stage=1,title="synthetic",batch_id=batch,groups=groups))
    wait(client,root+"/jobs/"+saved["job_id"])
    return root+"/revisions/"+saved["revision_id"]
