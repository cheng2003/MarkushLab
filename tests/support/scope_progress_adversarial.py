"""Shared scope progress adversarial fixtures and assertions."""
from itertools import product
from rdkit import Chem
from markush.claims import scope_progress, scope_audit as stage1_scope
from tests.support.stage_01 import project_client, save_rules
from tests.support.workflow import good


def hetero():
    # The independent answer uses fully specified molecules, with no dummy-atom joins.
    base = "Fc1nc({})cc({})c1"
    left, right = ("Br","Cl","I","N"), ("OC","OCC","OC(C)C","OC2CC2")
    rows = dict(zip("ABCD", zip(left,right)))
    data = ("id,SMILES\n" + "".join(f"{key},{base.format(a,b)}\n" for key,(a,b) in rows.items())).encode()
    group = dict(name="G", core=base.format("[*:12]","[*:9]"), assignments={
        k:[a+"[*:12]", "[*:9]"+b] for k,(a,b) in rows.items()})
    full = {Chem.MolToSmiles(Chem.MolFromSmiles(base.format(a,b))) for a,b in product(left,right)}
    return data,group,full


def partial(project_client, monkeypatch):
    client, root = project_client
    data, group, _ = hetero()
    batch = good(client.post(root + "/imports", files={"file":("small.csv",data)}))["batch_id"]
    with monkeypatch.context() as small:
        small.setattr(stage1_scope, "SCOPE_SECONDS", 0)
        revision, outcome = save_rules(client, root, batch, [group])
    assert outcome["draft_scope"]["work_limited"]
    monkeypatch.setattr(scope_progress, "SLICE_LIMIT", 5)
    return client,root,revision,f"{root}/revisions/{revision}"


def token(client,url):
    return {"expected_result_digest":good(client.get(url))["stage1_assessment"]["current"]["result_digest"]}


def advance(client,url):
    return good(client.post(url+"/scope/continue",json=token(client,url)))
