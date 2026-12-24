"""Shared stage1 assessments fixtures and assertions."""
from tests.support.stage_01 import save_rules
from tests.support.workflow import good


def sample(client, project):
    data = b"id,SMILES\nA,N#Cc1ccc(F)cc1\nB,N#Cc1ccc(Cl)cc1\n"
    batch = good(client.post(project + "/imports", files={"file": ("audit.csv", data)}))["batch_id"]
    group = dict(name="G", core="N#Cc1ccc([*:12])cc1", combinations=None,
                 assignments={"A": ["F[*:12]"], "B": ["Cl[*:12]"]})
    revision, outcome = save_rules(client, project, batch, [group])
    assert outcome["validation"]["status"] == "verified"
    return revision, f"{project}/revisions/{revision}"


def raw_snapshot(store, revision):
    with store.connection() as db:
        return tuple(db.execute("""
            SELECT r.data, j.result FROM revisions r
            JOIN jobs j ON j.target=r.id AND j.kind='coverage' AND j.project_id=r.project_id
            WHERE r.id=?""", (revision,)).fetchone())
