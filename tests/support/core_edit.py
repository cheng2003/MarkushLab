"""Shared core edit fixtures and assertions."""
from markush.chemistry import rebuild
from tests.support.stage_01 import project_client, save_rules
from tests.support.workflow import good


def start(project_client, group):
    client, project = project_client
    csv = "id,SMILES\n" + "".join(
        f"{key},{rebuild(group['core'], parts, x_sites=group.get('x_sites', 0), atom_choices=group.get('atom_choices'))}\n"
        for key, parts in group["assignments"].items())
    batch = good(client.post(project + "/imports", files={"file": ("fixture.csv", csv.encode(), "text/csv")}))["batch_id"]
    rev, outcome = save_rules(client, project, batch, [group])
    assert len(outcome['verified_ids']) == len(group['assignments'])
    return client, project, f"{project}/revisions/{rev}/core"


def bridge():
    return dict(name="G", core="CN(CC[*:2])C([*:11])[*:12]", assignments={
        "a": ["[*:2]NC[*:11]", "[H][*:12]"], "b": ["[*:2]OC[*:12]", "[H][*:11]"]})
