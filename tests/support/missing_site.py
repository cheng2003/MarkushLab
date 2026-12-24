"""Shared missing site fixtures and assertions."""
from markush.chemistry import import_csv, normalize_markush_smiles
from markush.substituents.drawing.catalog import catalog


CORE = "COc1ncc([*:5])cc1"


BATCH = ("COc1ncc(F)cc1", "COc1ncc(Br)cc1Cl", "COc1ncc(O)cc1C#N")


def drawing(core=CORE, targets=BATCH):
    data = "id,SMILES\n"+"".join(f"M{i},{value}\n" for i, value in enumerate(targets))
    rows = import_csv(data.encode())
    result = catalog(dict(records=rows, formula=dict(core=normalize_markush_smiles(core)), protected=[], history={}))
    return result, rows
