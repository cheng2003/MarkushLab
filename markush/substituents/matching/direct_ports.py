"""Resolve the local end of a contracted linker on the original labelled scaffold."""
import json

from markush.chem.links import linked_r_layout
from markush.chem.rebuild import DIRECT_ASSIGNMENT_TERMS


def direct_port(core, root, bond):
    """Return the scaffold dummy index and internal port, or None on a regular bond."""
    if not bond.HasProp(DIRECT_ASSIGNMENT_TERMS):
        return None
    sites = {term.partition("=")[0] for term in json.loads(bond.GetProp(DIRECT_ASSIGNMENT_TERMS))
             if term.startswith("R") and "=" in term}
    if not sites:
        return None
    layout = linked_r_layout(core)
    matches = [(atom.GetIdx(), end["port"]) for atom in core.GetAtomWithIdx(root).GetNeighbors()
               if not atom.GetAtomicNum() and (site := f"R{atom.GetAtomMapNum()}") in sites
               for end in layout.get(site, ()) if end["atom_index"] == root]
    if len(matches) != 1:
        raise ValueError("无法确定直接连接键对应的母核端点。")
    return matches[0]
