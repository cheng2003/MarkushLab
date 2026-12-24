"""Shared stage1 change guard fixtures and assertions."""
import pytest
from tests.support.stage_01 import project_client, save_rules
from tests.support.workflow import good


@pytest.fixture
def base(project_client):
    client, root = project_client
    csv = b"id,SMILES\np,CCOc1ccc(Cl)cc1\nq,CCOc1ccc(F)cc1\n"
    batch = good(client.post(root + "/imports", files={"file": ("row.csv", csv, "text/csv")}))["batch_id"]
    group = dict(name="G", core="CCOc1ccc([*:7])cc1", assignments={"p": ["Cl[*:7]"], "q": ["F[*:7]"]})
    revision, result = save_rules(client, root, batch, [group])
    assert result["verified_ids"] == ["p", "q"]
    path = f"{root}/revisions/{revision}"
    rules = good(client.get(path))["revision"]["data"]
    rules["parent_id"] = revision
    return client, root, path, rules


def approve(detail):
    return {"preview_id": detail["preview_id"], "choice": "strict", "confirmed": True}
