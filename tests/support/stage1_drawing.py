"""Shared stage1 drawing fixtures and assertions."""
from tests.support.stage_01 import project_client
from tests.support.workflow import good, wait_job


BASE = "N#Cc1cc(Cl)cc({})c1"


CORE = BASE.format("[*:17][*:26][*:32]")


def sample(tails=("CO","CN","CO")):
    return ("id,SMILES\n"+"".join(f"{chr(65+i)},{BASE.format(tail)}\n" for i,tail in enumerate(tails))).encode()


def setup(project_client, data=None, auto=False):
    client, root = project_client
    imported = good(client.post(root+"/imports", params={"auto_draft":auto},
                                files={"file":("test.csv",data or sample())}))
    wait_job(client,root,imported["job_id"])
    batch = imported["batch_id"]
    return client, root, batch, root+"/batches/"+batch+"/drawing"


def start(client, root, path, head=None, core=CORE, choices=None):
    body = dict(core=core, expected_head=head, atom_choices=choices)
    job = good(client.post(path,json=body))["job_id"]
    result = wait_job(client,root,job)
    return dict(job_id=job,expected_head=head),result


def pick(trial, ids):
    family, = trial["families"]
    option, = [o for o in family["options"]
               if {"R17=C([*:1])[*:17]", "R26=[*:1]-[*:2]"} <= set(o["assignments"][ids[0]])]
    return dict(family=family["key"], option=option["key"], ids=ids)


def save(client, path, body):
    plan = good(client.post(path+"/preview",json=body))
    assert plan["strict"]["requires_confirmation"] and not plan["strict"].get("blocked_reasons")
    token = dict(expected_head=body["expected_head"],preview_id=plan["preview_id"],confirmed=True)
    return good(client.post(path+"/apply",json=token))["revision_id"]
