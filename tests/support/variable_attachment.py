"""Shared variable attachment fixtures and assertions."""
from itertools import product
from markush.chemistry import import_csv, normalize_markush_smiles
from markush.formulas.variable_attachment import diagram


LEFT = ('O=C1NCc2c({})cccc21','O=C1NCc2cc({})ccc21','O=C1NCc2ccc({})cc21','O=C1NCc2cccc({})c21')


RIGHT = ('c3ccc(C(=O)NC)cc3','c3cccc(C(=O)NC)c3','c3ccccc3C(=O)NC')


def formula(text):
    return dict(core=normalize_markush_smiles(text), x_sites=None, atom_choices=None)


def ring_rule(group):
    view = diagram(group)
    return dict(basis=view["basis"], ends=[
        dict(site=end["site"], anchor=end["anchor"], targets=max(end["rings"],key=len))
        for end in view["ends"] if end["rings"]], pairs=[])


def records():
    data = ["ID,SMILES"]
    for i,j,k in product(range(4),range(3),range(2)):
        data.append(f"M{i}{j}{k},"+LEFT[i].format(("CO","OC")[k]+RIGHT[j]))
    return import_csv("\n".join(data).encode(),retain_unspecified=True)
