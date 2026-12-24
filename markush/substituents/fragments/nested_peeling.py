"""Multi-level recursive substituent peeling (R1 -> R1a -> R1b -> R1c) with RDKit round-trip verification.

Separates complex substituent fragments into:
- a clean, L3-classifiable parent core (e.g., methoxy, methyl, piperidin-4-yl, phenyl), and
- detached substituent branch(es) pushed down to the next sub-variable layer (R1a -> R1b -> R1c).

Every single peel step is verified by re-joining the parent scaffold and detached branches
with ``Chem.molzip`` and confirming exact canonical isomeric SMILES equality with the original.
"""

from rdkit import Chem

from markush.claims.generalization import (
    _connected_ring_systems,
    _is_terminal_double_oxygen,
    _parse_fragment,
    _strip_regular_hydrogens,
    classify_fragment,
)
from markush.claims.upper_layering import UPPER_PORT, canonical, join_branch, normalized_fragment


MAX_PEEL_DEPTH = 3
_H_PARAMS = Chem.SmilesParserParams()
_H_PARAMS.removeHs = False


def _h_cap(port):
    return Chem.MolFromSmiles(f"[H][*:{port}]", _H_PARAMS)


def _is_saturated_acyclic_carbon(atom):
    if atom.GetAtomicNum() != 6 or atom.IsInRing() or atom.GetFormalCharge() != 0:
        return False
    for bond in atom.GetBonds():
        other = bond.GetOtherAtom(atom)
        if other.GetAtomicNum() > 1 and bond.GetBondType() != Chem.BondType.SINGLE:
            return False
    return True


def _grow_saturated_carbon_chain(mol, seeds, forbidden, *, max_carbons=6):
    visited = set()
    queue = [idx for idx in seeds if idx not in forbidden]
    while queue and len(visited) < max_carbons:
        idx = queue.pop(0)
        if idx in visited or idx in forbidden:
            continue
        atom = mol.GetAtomWithIdx(idx)
        if not _is_saturated_acyclic_carbon(atom):
            continue
        visited.add(idx)
        for nbr in atom.GetNeighbors():
            nidx = nbr.GetIdx()
            if nidx in visited or nidx in forbidden:
                continue
            bond = mol.GetBondBetweenAtoms(idx, nidx)
            if bond.GetBondType() == Chem.BondType.SINGLE and _is_saturated_acyclic_carbon(nbr):
                queue.append(nidx)
    return visited


def _grow_unsaturated_carbon_chain(mol, seed, forbidden, *, max_carbons=6):
    visited = set()
    queue = [seed]
    while queue and len(visited) < max_carbons:
        idx = queue.pop(0)
        if idx in visited or idx in forbidden:
            continue
        atom = mol.GetAtomWithIdx(idx)
        if atom.GetAtomicNum() != 6 or atom.IsInRing() or atom.GetFormalCharge() != 0:
            continue
        # Do not absorb carbonyl carbon or cyano carbon into an alkenyl/alkynyl parent chain.
        if any(
            nbr.GetAtomicNum() not in (0, 1, 6)
            and mol.GetBondBetweenAtoms(idx, nbr.GetIdx()).GetBondType() != Chem.BondType.SINGLE
            for nbr in atom.GetNeighbors()
        ):
            continue
        visited.add(idx)
        for nbr in atom.GetNeighbors():
            nidx = nbr.GetIdx()
            if nidx not in visited and nidx not in forbidden and nbr.GetAtomicNum() == 6 and not nbr.IsInRing():
                queue.append(nidx)
    return visited


def _parent_atom_indices(mol, port, root):
    """Determine the natural chemical parent core atom indices (including port)."""
    port_idx = port.GetIdx()
    root_idx = root.GetIdx()
    atom_rings = mol.GetRingInfo().AtomRings()

    # Case A: Attachment directly on a ring -> the connected ring system is the parent core.
    if root.IsInRing():
        for system in _connected_ring_systems(atom_rings):
            if root_idx in system:
                return system | {port_idx}
        return None

    atomic = root.GetAtomicNum()

    # Case B1: Alkoxy-like [*]-O-(saturated carbon chain)
    if atomic == 8:
        carbon_seeds = [
            nbr.GetIdx() for nbr in root.GetNeighbors()
            if nbr.GetIdx() != port_idx
            and mol.GetBondBetweenAtoms(root_idx, nbr.GetIdx()).GetBondType() == Chem.BondType.SINGLE
            and _is_saturated_acyclic_carbon(nbr)
        ]
        if not carbon_seeds:
            return None
        chain = _grow_saturated_carbon_chain(mol, carbon_seeds, {port_idx, root_idx})
        return ({port_idx, root_idx} | chain) if chain else None

    # Case B2: Alkylamino-like [*]-N-(saturated carbon chain), ring-amino [*]-NH-(ring), or substituted amino
    if atomic == 7:
        other_nbrs = [
            nbr for nbr in root.GetNeighbors()
            if nbr.GetIdx() != port_idx
            and mol.GetBondBetweenAtoms(root_idx, nbr.GetIdx()).GetBondType() == Chem.BondType.SINGLE
        ]
        # If [*]-NH-(substituted ring), keep [*]-NH-(ring system) intact as ring-amino parent core!
        if len(other_nbrs) == 1 and other_nbrs[0].IsInRing():
            ring_nbr = other_nbrs[0]
            for system in _connected_ring_systems(atom_rings):
                if ring_nbr.GetIdx() in system:
                    return {port_idx, root_idx} | system
        carbon_seeds = [nbr.GetIdx() for nbr in other_nbrs if _is_saturated_acyclic_carbon(nbr)]
        if carbon_seeds:
            chain = _grow_saturated_carbon_chain(mol, carbon_seeds, {port_idx, root_idx})
            if chain:
                return {port_idx, root_idx} | chain
        if root.GetFormalCharge() == 0 and other_nbrs:
            return {port_idx, root_idx}
        return None

    # Case B3: Alkyl / alkenyl / alkynyl [*]-C...
    if atomic == 6:
        if _is_saturated_acyclic_carbon(root):
            chain = _grow_saturated_carbon_chain(mol, [root_idx], {port_idx})
            return ({port_idx} | chain) if chain else None
        chain = _grow_unsaturated_carbon_chain(mol, root_idx, {port_idx})
        return ({port_idx} | chain) if len(chain) >= 2 else None

    # Case B4: Substituted sulfonyl [*]-S(=O)(=O)-(ring or chain)
    if atomic == 16 and root.GetDegree() == 4:
        double_os = [nbr.GetIdx() for nbr in root.GetNeighbors() if _is_terminal_double_oxygen(nbr, root_idx)]
        if len(double_os) == 2:
            other = [
                nbr for nbr in root.GetNeighbors()
                if nbr.GetIdx() != port_idx and nbr.GetIdx() not in double_os
            ]
            if len(other) == 1:
                sub_root = other[0]
                base = {port_idx, root_idx, *double_os}
                if sub_root.IsInRing():
                    for system in _connected_ring_systems(atom_rings):
                        if sub_root.GetIdx() in system:
                            return base | system
                elif _is_saturated_acyclic_carbon(sub_root):
                    chain = _grow_saturated_carbon_chain(mol, [sub_root.GetIdx()], base)
                    if chain:
                        return base | chain
    return None


def peel_once(smiles, *, rule_set=None):
    """Peel exocyclic substituents off a single complex fragment if it yields a verified L3 parent.

    Returns ``None`` if the fragment is already L3-covered, is a protected direction-sensitive
    special group (amido/acyl/sulfoximine), or cannot be cleanly peeled with exact round-trip.
    """
    norm_mol = normalized_fragment(smiles)
    if norm_mol is None:
        return None
    norm_smiles = canonical(norm_mol)

    info = classify_fragment(norm_smiles, rule_set=rule_set)
    if info["kind"] != "substituent" or info["covered"]:
        return None
    if info.get("l2") is not None or info.get("special_group") in {"amido", "acyl", "sulfoximine"}:
        return None

    raw = _parse_fragment(norm_smiles)
    if raw is None:
        return None
    mol = _strip_regular_hydrogens(raw)
    if mol is None:
        return None

    ports = [atom for atom in mol.GetAtoms() if atom.GetAtomicNum() == 0]
    if len(ports) != 1 or ports[0].GetDegree() != 1:
        return None
    port = ports[0]
    if port.GetBonds()[0].GetBondType() != Chem.BondType.SINGLE:
        return None
    root = port.GetNeighbors()[0]

    parent_atoms = _parent_atom_indices(mol, port, root)
    if not parent_atoms:
        return None

    # Include any deuterium attached directly to parent atoms so isotope labels stay intact.
    for idx in list(parent_atoms):
        for nbr in mol.GetAtomWithIdx(idx).GetNeighbors():
            if nbr.GetAtomicNum() == 1 and nbr.GetIsotope() == 2:
                parent_atoms.add(nbr.GetIdx())

    cut_bonds = []
    for bond in mol.GetBonds():
        a, b = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        if (a in parent_atoms) != (b in parent_atoms):
            if bond.IsInRing() or bond.GetBondType() != Chem.BondType.SINGLE:
                return None
            cut_bonds.append(bond.GetIdx())

    if not cut_bonds:
        return None

    dummy_labels = [(UPPER_PORT + idx, UPPER_PORT + idx) for idx in range(len(cut_bonds))]
    try:
        pieces = Chem.FragmentOnBonds(mol, cut_bonds, dummyLabels=dummy_labels)
        frags = Chem.GetMolFrags(pieces, asMols=True)
    except (ValueError, RuntimeError):
        return None

    parent_scaffold = None
    branches = []
    for frag in frags:
        for atom in frag.GetAtoms():
            if atom.GetAtomicNum() == 0 and atom.GetIsotope() >= UPPER_PORT and not atom.GetAtomMapNum():
                atom.SetAtomMapNum(atom.GetIsotope())
                atom.SetIsotope(0)
        port_nums = [atom.GetAtomMapNum() for atom in frag.GetAtoms() if atom.GetAtomicNum() == 0]
        if 1 in port_nums:
            parent_scaffold = frag
        else:
            branches.append(frag)

    if parent_scaffold is None or len(branches) != len(cut_bonds):
        return None
    if parent_scaffold.GetNumHeavyAtoms() >= mol.GetNumHeavyAtoms():
        return None
    if any(branch.GetNumHeavyAtoms() < 1 for branch in branches):
        return None

    # Round-trip verification: re-joining parent scaffold + all branches must reproduce norm_smiles.
    rebuilt = canonical(parent_scaffold)
    for branch in branches:
        rebuilt = join_branch(Chem.MolFromSmiles(rebuilt), branch)
        if not rebuilt:
            return None
    if rebuilt != norm_smiles:
        return None

    # Cap all substituent ports on parent_scaffold with H to get the clean parent base.
    parent_base = canonical(parent_scaffold)
    for offset in range(len(cut_bonds)):
        parent_base = join_branch(Chem.MolFromSmiles(parent_base), _h_cap(UPPER_PORT + offset))
        if not parent_base:
            return None

    parent_info = classify_fragment(parent_base, rule_set=rule_set)
    if not parent_info["covered"]:
        return None

    # Normalize each detached branch to port [*:1].
    normalized_subs = []
    for branch in branches:
        copy = Chem.Mol(branch)
        for atom in copy.GetAtoms():
            if atom.GetAtomicNum() == 0:
                atom.SetAtomMapNum(1)
        normalized_subs.append(canonical(copy))

    return {
        "original": norm_smiles,
        "parent_scaffold": canonical(parent_scaffold),
        "parent_base": parent_base,
        "parent_l3": parent_info["l3"],
        "substituents": normalized_subs,
        "verified": True,
    }


def sub_layer_name(base_label, depth):
    """Name nested sub-variables R1 -> R1a -> R1b -> R1c (1-indexed depth)."""
    suffix = chr(ord("a") + depth - 1) if depth <= 26 else f"a{depth - 26}"
    return f"{base_label}{suffix}"


def _next_sub_name(base_label, used):
    index = 1
    while True:
        candidate = sub_layer_name(base_label, index)
        if candidate not in used:
            return candidate
        index += 1


def _remap_single_port(smiles, site_num):
    """Remap a single-port SMILES dummy atom to ``[*:site_num]`` for consistent display."""
    if not site_num:
        return smiles
    mol = normalized_fragment(smiles)
    if mol is None:
        return smiles
    for atom in mol.GetAtoms():
        if atom.GetAtomicNum() == 0:
            atom.SetAtomMapNum(site_num)
    return canonical(mol)


def peel_variable_hierarchy(base_label, items, *, used_names=(), site_num=None, max_depth=MAX_PEEL_DEPTH,
                            rule_set=None):
    """Recursively peel complex fragments into R1 -> R1a -> R1b -> R1c layers.

    Returns ``(updated_items, peeled_layer, sub_layer_reports)`` where:
    - ``updated_items`` has ``classify_smiles`` and ``substituted_by`` populated for peeled fragments
    - ``peeled_layer`` summarizes the concrete parent skeletons at this level (or None if nothing peeled)
    - ``sub_layer_reports`` is an ordered flat list of generalized sub-variable reports (depth 1..max_depth)
    """
    from markush.claims.generalization import generalize_variable

    used = set(used_names)

    def _run(var_label, layer_items, depth, port_site):
        next_name = _next_sub_name(base_label, used) if depth < max_depth else None
        updated = []
        next_sub_items = []
        all_parents = []
        substituted_parents = []
        peeled_count = 0

        for entry in layer_items:
            if entry.get("classify_smiles"):
                updated.append(entry)
                continue
            peeled = peel_once(entry["smiles"], rule_set=rule_set) if next_name else None
            if peeled:
                peeled_count += 1
                parent_disp = _remap_single_port(peeled["parent_base"], port_site) if port_site else peeled["parent_base"]
                if parent_disp not in all_parents:
                    all_parents.append(parent_disp)
                if parent_disp not in substituted_parents:
                    substituted_parents.append(parent_disp)
                updated.append({
                    **entry,
                    "classify_smiles": peeled["parent_base"],
                    "substituted_by": [next_name],
                    "peeled_parent_display": parent_disp,
                })
                for sub_smi in peeled["substituents"]:
                    next_sub_items.append({
                        "smiles": sub_smi,
                        "input_ids": list(entry.get("input_ids") or ()),
                    })
            else:
                updated.append(entry)
                info = classify_fragment(entry["smiles"], rule_set=rule_set)
                if info["kind"] == "substituent":
                    disp = _remap_single_port(entry["smiles"], port_site) if port_site else entry["smiles"]
                    if disp not in all_parents:
                        all_parents.append(disp)

        if not peeled_count:
            return updated, None, []

        used.add(next_name)
        peeled_layer = {
            "sub_variable": next_name,
            "all_parents": all_parents,
            "substituted_parents": substituted_parents,
            "peel_count": peeled_count,
        }

        # Deduplicate next_sub_items by SMILES while merging input_ids.
        dedup_map = {}
        for item in next_sub_items:
            bucket = dedup_map.setdefault(item["smiles"], [])
            for ident in item["input_ids"]:
                if ident not in bucket:
                    bucket.append(ident)
        sub_inputs = [{"smiles": smi, "input_ids": ids} for smi, ids in dedup_map.items()]

        sub_updated, sub_peeled_layer, deeper_reports = _run(next_name, sub_inputs, depth + 1, None)
        sub_report = generalize_variable(next_name, sub_updated, rule_set=rule_set)
        sub_report.update({
            "parent_variable": var_label,
            "is_sub_variable": True,
            "source": "peeled",
            "depth": depth + 1,
            "peeled_layer": sub_peeled_layer,
            "concrete_smiles": [item["smiles"] for item in sub_inputs],
        })
        return updated, peeled_layer, [sub_report, *deeper_reports]

    return _run(base_label, items, 0, site_num)

