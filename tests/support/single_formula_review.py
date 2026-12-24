"""Shared single formula review fixtures and assertions."""
from markush.chemistry import import_csv


def samples(*molecules):
    data = "ID,SMILES\n" + "".join(f"a{i},{sm}\n" for i, sm in enumerate(molecules))
    return import_csv(data.encode(), retain_unspecified=True)
