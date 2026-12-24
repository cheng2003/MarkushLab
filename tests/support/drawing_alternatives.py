"""Shared drawing alternatives fixtures and assertions."""
from markush.chemistry import import_csv, normalize_markush_smiles
from markush.contracts import DrawingPreview
from markush.substituents.drawing.catalog import catalog, make_plan


def drawing(core="c1ccc([*:1][*:2])cc1", smiles=("CCc1ccccc1", "NNc1ccccc1")):
    rows = import_csv(("id,SMILES\n" + "".join(f"K{i},{s}\n" for i, s in enumerate(smiles))).encode())
    formula = dict(core=normalize_markush_smiles(core), x_sites=None, atom_choices=None)
    trial = catalog(dict(formula=formula, records=rows, protected=[], history={}))
    body = DrawingPreview(job_id="synthetic", expected_head=None)
    baseline = make_plan("b", None, rows, None, {}, trial, body)
    return dict(batch="b", previous=None, records=rows, prior=None, history={}, decisions=[],
                trial=trial, body=body, baseline=baseline)
