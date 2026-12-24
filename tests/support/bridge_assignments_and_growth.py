"""Shared bridge assignments and growth fixtures and assertions."""
from markush.chemistry import import_csv, normalize_markush_smiles


CORE = "NC([*:1])([*:2])C([*:3])C([*:4])([*:5])F"


SELF_CONTAINED = "NC1(Cl)CC(F)(Br)[C@H]1C"


def example(smiles):
    rows = import_csv(f"ID,SMILES\nA,{smiles}\n".encode(), retain_unspecified=True)
    return dict(core=normalize_markush_smiles(CORE)), rows
