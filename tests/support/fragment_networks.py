"""Shared fragment networks fixtures and assertions."""
from markush.chemistry import import_csv, normalize_markush_smiles
from markush.substituents.drawing.scratch import job_payload
from tests.support.review_examples import table


def dataset(core, smiles, **fields):
    formula = dict(core=normalize_markush_smiles(core), **fields)
    rows = import_csv(table(smiles).encode(), retain_unspecified=True)
    return job_payload(formula, None, False, "test", rows, dict(protected=[], history={}))


MIXED = "N[C0-C2]c1cc([*:7][*:14])ccc1Cl"
