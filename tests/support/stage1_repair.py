"""Shared stage1 repair fixtures and assertions."""
from tests.support.stage1_test_actions import core_edit
from markush.chemistry import molecule, rebuild
from markush.linked_r_batch import linked_r_chain
from tests.support.stage_01 import project_client, save_rules
from tests.support.workflow import good, wait_job


OLD_CORE = "Oc1ccc([*:3][*:8])cc1"


EXTENDED_CORE = "Oc1ccc([*:3][*:8][*:9])cc1"


def _optional_bond_case(client, project, ids=("private-A", "private-B")):
    edge, = linked_r_chain(molecule(OLD_CORE))
    parts = [f"R3=C([*:{edge.anchor}])[*:{edge.join}]", f"R8=F[*:{edge.join}]"]
    smiles = rebuild(OLD_CORE, parts)
    csv = "id,SMILES\n" + "\n".join(f"{identifier},{smiles}" for identifier in ids)
    batch = good(client.post(project + "/imports", files={"file": ("repair.csv", csv.encode())}))["batch_id"]
    revision, result = save_rules(client, project, batch, [{
        "name": "series", "core": OLD_CORE,
        "assignments": {identifier: parts for identifier in ids},
    }])
    assert result["exact"]
    edited = good(core_edit(client, f"{project}/revisions/{revision}/core", json={
        "group": "series", "replacement": EXTENDED_CORE,
    }))
    wait_job(client, project, edited["job_id"])
    return f"{project}/revisions/{edited['revision_id']}"


def _repair(**extra):
    return {"group": "series", "ai_assign": True, "review_exceptions": True, **extra}
