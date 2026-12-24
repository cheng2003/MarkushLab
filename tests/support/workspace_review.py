"""Shared workspace review fixtures and assertions."""
from tests.support.workspace_v2 import post, upload, wait


SERIES = ("ID,SMILES\n001,CCCOc1ccc(F)cc1\n002,CCCOc1ccc(F)cc1\n003,CCCCOc1ccc(F)cc1\n"
          "004,COc1ccc(F)cc1\n005,CCOc1ccc(Cl)cc1\n006,broken\n")


def save_first(client, root, text=SERIES, core="[*:1]Oc1ccc(F)cc1"):
    batch = upload(client, root, text).json()["batch_id"]
    path = root+"/batches/"+batch+"/drawing"
    trial = post(client, path, json={"core": core, "expected_head": None})
    wait(client, root+"/jobs/"+trial["job_id"])
    preview = post(client, path+"/preview", json={"job_id": trial["job_id"], "expected_head": None})
    saved = post(client, path+"/apply", json={"expected_head": None, "preview_id": preview["preview_id"],
                                             "confirmed": True})
    return root+"/revisions/"+saved["revision_id"]


def apply(client, base, preview):
    return post(client, base+"/changes/apply", json=dict(preview_id=preview["preview_id"], choice="strict",
                                                        confirmed=True))["revision_id"]
