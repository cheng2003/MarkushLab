"""Canonical fragments, dummy attachment ports and exact RDKit branch joins."""

from rdkit import Chem

from .inputs import molecule


UPPER_PORT = 2
_smiles_params = Chem.SmilesParserParams()
_smiles_params.removeHs = False
HYDROGEN = {port: Chem.MolFromSmiles(f"[H][*:{port}]", _smiles_params) for port in (2, 3)}


def canonical(mol):
    return Chem.MolToSmiles(mol, isomericSmiles=True, canonical=True)


def normalized_fragment(smiles):
    mol = molecule(smiles)
    if mol is None or len(Chem.GetMolFrags(mol)) != 1:
        return None
    ports = [atom for atom in mol.GetAtoms() if not atom.GetAtomicNum()]
    if len(ports) != 1 or ports[0].GetDegree() != 1 or not ports[0].GetAtomMapNum():
        return None
    ports[0].SetAtomMapNum(1)
    return mol


def join_branch(scaffold, branch):
    params = Chem.MolzipParams()
    params.label = Chem.MolzipLabel.AtomMapNumber
    with Chem.rdBase.BlockLogs():
        result = Chem.molzip(scaffold, branch, params)
        if result is None:
            return None
        Chem.SanitizeMol(result)
        result = Chem.RemoveHs(result)
        Chem.AssignStereochemistry(result, cleanIt=True, force=True)
        return canonical(result)
