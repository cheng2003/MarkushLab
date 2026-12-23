"""Whole variable regions are located independently of the eventual cuts."""
import pytest

from markush.chemistry import import_csv, normalize_markush_smiles, rebuild
from markush.drawing_scratch import job_payload
from markush.stage1_drawing import catalog
from review_examples import series, table


def dataset(core, smiles, **fields):
    formula = dict(core=normalize_markush_smiles(core), **fields)
    rows = import_csv(table(smiles).encode(), retain_unspecified=True)
    return job_payload(formula, None, False, "test", rows, dict(protected=[], history={}))


def choices(trial, key):
    if key in trial["auto"]:
        return [trial["auto"][key]]
    return [o["assignments"][key] for f in trial["families"] if key in f["ids"] for o in f["options"]]


MIXED = "N[C0-C2]c1cc([*:7][*:14])ccc1Cl"


@pytest.mark.parametrize("core,smi,count", [
    (MIXED, "Nc1cc(CCO)ccc1Cl", 2),
    (MIXED, "NCCc1cc(CCO)ccc1Cl", 2),
    (MIXED, "NCCCc1cc(CCO)ccc1Cl", 0),
    ("F[C0-C2][*:17]", "FOC", 1),
    ("F[C1-C2][*:17]", "FOC", 0),
    ("F[C1-C2][*:17]", "FCCOC", 2),
    ("F[*:17][C0-C2]Cl", "FOCl", 1),
    ("F[*:17][C0-C2]Cl", "FOCCCl", 3),
    ("F[C0-C1][*:17][C0-C1]Cl", "FOCl", 1),
])
def test_length_and_other_regions_are_checked_together(core, smi, count):
    data = dataset(core, [smi])
    trial = catalog(data)
    assert not trial["network"]["blocked"]
    options = choices(trial, "001")
    assert len(options) == count
    assert all(rebuild(trial["core"], parts) == data["records"][0]["key"] for parts in options)
    if not count:
        assert trial["pending"] and not trial["auto"]
