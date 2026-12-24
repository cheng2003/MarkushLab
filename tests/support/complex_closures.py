"""Shared complex closures fixtures and assertions."""
from markush.chemistry import import_csv, normalize_markush_smiles
from markush.substituents.drawing.catalog import catalog
from tests.support.feedback_followup import make_rows


def trial(core, values, **kwargs):
    records = import_csv(make_rows(values).encode(), retain_unspecified=True)
    return catalog(dict(formula=dict(core=normalize_markush_smiles(core)), records=records,
                        history={}, protected=[], **kwargs))
