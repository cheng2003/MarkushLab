"""Shared stage1 integrity fixtures and assertions."""
from markush.chemistry import import_csv, rebuild
from markush.contracts import Revision
from markush.revisions.validation import clean_stage1
from markush.work import calculate
from tests.support.workflow import good


def series(core, assignments, combinations=None, name="G"):
    return dict(name=name, core=core, assignments=assignments, combinations=combinations)


def inputs(core, assignments):
    return ("id,SMILES\n" + "".join(f"{k},{rebuild(core, v)}\n" for k, v in assignments.items())).encode()


def upload(client, project, data):
    return good(client.post(project + "/imports", files={"file": ("check.csv", data)}))["batch_id"]


def compute(data, groups, **options):
    rules = Revision(batch_id="b", stage=1, title="test", groups=groups, **options).model_dump()
    return calculate(import_csv(data, retain_unspecified=True), rules, [], lambda _: None)
