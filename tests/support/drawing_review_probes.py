"""Shared drawing review probes fixtures and assertions."""
from rdkit import Chem
from markush.substituents.review.assignment_trace import input_assignment_trace
from markush.chemistry import import_csv, normalize_markush_smiles
from markush.substituents.drawing.scratch import job_payload
from markush.substituents.drawing.catalog import catalog
from tests.support.review_examples import table


def trial_for(core, values):
    rows = import_csv(table(values).encode(), retain_unspecified=True)
    group = dict(core=normalize_markush_smiles(core), x_sites=None, atom_choices=None)
    trial = catalog(job_payload(group, None, False, "", rows, dict(history={}, protected=[])))
    return group, rows, trial


def reverse(smiles):
    mol = Chem.MolFromSmiles(smiles)
    return Chem.MolToSmiles(Chem.RenumberAtoms(mol, list(reversed(range(mol.GetNumAtoms())))),
                            isomericSmiles=True, canonical=False)


def allocations(trial):
    result = {k: [terms] for k, terms in trial["auto"].items()}
    for family in trial["families"]:
        for key in family["ids"]:
            result[key] = [o["assignments"][key] for o in family["options"]]
    return result


def projection(group, record, parts):
    assigned = dict(group, assignments={record["id"]: parts}, name="synthetic")
    result = input_assignment_trace(record, dict(groups=[assigned]))
    assert result["status"] == "rebuilt"
    terms = result["assignments"][0]["terms"]
    assert all(t["alignment"] == "unique" for t in terms)
    return {tuple(t["slots"]): t for t in terms}
