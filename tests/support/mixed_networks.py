"""Shared mixed networks fixtures and assertions."""
from rdkit import Chem
from markush.chemistry import identity, import_csv, molecule, normalize_markush_smiles, rebuild
from markush.substituents.drawing.catalog import catalog


MIX = "[*:1]c1nc([*:7][*:13])c(Cl)cc1[*:2]c2ccncc2"


SAMPLES = [hal + "c1nc(CO)c(Cl)cc1Oc2ccncc2" for hal in ("F", "Br", "I")]


def rows(values):
    data = "id,smiles\n" + "".join(f"{i},{v}\n" for i, v in enumerate(values, 1))
    return import_csv(data.encode(), retain_unspecified=True)


def match(core, values, **kwargs):
    core = normalize_markush_smiles(core)
    rec = rows(values)
    assert all(not r["problems"] for r in rec)
    response = catalog(dict(formula=dict(core=core, **kwargs), records=rec, protected=[], history={}))
    for key, parts in response["auto"].items():
        assert rebuild(core, parts, **kwargs) == rec[int(key)-1]["key"]
    return response


def bare(value):
    return identity(Chem.DeleteSubstructs(molecule(value), Chem.MolFromSmarts("[#0]")))
