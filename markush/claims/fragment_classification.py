"""Classify a concrete fragment against compiled rules without constructing claim text."""

from collections import Counter
from typing import NamedTuple

from rdkit import Chem

from markush.chem.branches import HYDROGEN, UPPER_PORT, join_branch
from .generalization_rules import DEFAULT_COMPILED


HALOGENS = {9, 17, 35, 53}
HALOGEN_NAMES = {9: "氟", 17: "氯", 35: "溴", 53: "碘"}
HETERO_ELEMENT_NAMES = {7: "N", 8: "O", 16: "S"}
HETERO_ELEMENT_ZH = {7: "氮", 8: "氧", 16: "硫"}

_PARSE_KEEP_H = Chem.SmilesParserParams()
_PARSE_KEEP_H.removeHs = False
_PARSE_KEEP_H.parseName = False


def _parse_fragment(smiles):
    if not smiles:
        return None
    with Chem.rdBase.BlockLogs():
        return Chem.MolFromSmiles(smiles, _PARSE_KEEP_H)


def _strip_regular_hydrogens(mol):
    """Remove explicit 1H while keeping deuterium ([2H]) and dummy atoms."""
    editable = Chem.RWMol(mol)
    remove = [
        atom.GetIdx() for atom in editable.GetAtoms() if atom.GetAtomicNum() == 1 and atom.GetIsotope() == 0
    ]
    for idx in sorted(remove, reverse=True):
        editable.RemoveAtom(idx)
    cleaned = editable.GetMol()
    try:
        Chem.SanitizeMol(cleaned)
    except (ValueError, RuntimeError):
        return None
    return cleaned


def _is_terminal_double_oxygen(atom, parent_idx):
    if atom.GetAtomicNum() != 8 or atom.GetDegree() != 1:
        return False
    bond = atom.GetBonds()[0]
    return bond.GetOtherAtomIdx(atom.GetIdx()) == parent_idx and bond.GetBondType() == Chem.BondType.DOUBLE


def _is_carbonyl_carbon(atom, exclude_idx):
    if atom.GetAtomicNum() != 6:
        return False
    for neighbor in atom.GetNeighbors():
        if neighbor.GetIdx() == exclude_idx:
            continue
        if _is_terminal_double_oxygen(neighbor, atom.GetIdx()):
            return True
    return False


def _connected_ring_systems(atom_rings):
    """Group rings into connected ring systems (fused / spiro / bridged)."""
    remaining = [set(ring) for ring in atom_rings]
    systems = []
    while remaining:
        current = remaining.pop(0)
        changed = True
        while changed:
            changed = False
            rest = []
            for ring in remaining:
                if current & ring:
                    current |= ring
                    changed = True
                else:
                    rest.append(ring)
            remaining = rest
        systems.append(current)
    return systems


def _benzo_fused_heterocycle_size(mol, atom_rings):
    """Detect benzene ring(s) fused to non-aromatic heterocycle(s).

    Returns the non-benzene heterocycle atom count (including shared fusion atoms,
    e.g., tetrahydroquinoline = 6, indoline = 5), or None if not benzo-fused heterocycle.
    """
    benzene_rings = []
    non_aromatic_hetero_rings = []
    for ring in atom_rings:
        atoms = [mol.GetAtomWithIdx(i) for i in ring]
        all_aromatic = all(atom.GetIsAromatic() for atom in atoms)
        has_hetero = any(atom.GetAtomicNum() != 6 for atom in atoms)
        if all_aromatic and not has_hetero and len(ring) == 6:
            benzene_rings.append(set(ring))
        elif not all_aromatic and has_hetero:
            non_aromatic_hetero_rings.append(set(ring))
        elif all_aromatic and has_hetero:
            return None
        else:
            non_aromatic_hetero_rings.append(set(ring))

    if not benzene_rings or not non_aromatic_hetero_rings:
        return None
    benzene_union = set().union(*benzene_rings)
    hetero_union = set().union(*non_aromatic_hetero_rings)
    if len(benzene_union & hetero_union) < 2:
        return None
    if not any(mol.GetAtomWithIdx(i).GetAtomicNum() != 6 for i in hetero_union):
        return None
    return len(hetero_union)


def _ring_heteroatom_stats(mol, ring_system):
    counts = Counter(
        mol.GetAtomWithIdx(i).GetAtomicNum() for i in ring_system if mol.GetAtomWithIdx(i).GetAtomicNum() != 6
    )
    if not counts:
        return None
    return {
        "count": sum(counts.values()),
        "elements": sorted(HETERO_ELEMENT_NAMES.get(num, str(num)) for num in counts),
    }


def _connection_mode(mol, root, has_rings):
    atomic = root.GetAtomicNum()
    if root.IsInRing():
        if atomic == 6:
            return "ring_C"
        if atomic == 7:
            return "ring_N"
        return "ring_hetero"
    if has_rings:
        return "linker_ring"
    if atomic in HALOGENS:
        return "halogen"
    if atomic == 8:
        return "O"
    if atomic == 7:
        return "N"
    if atomic == 16:
        return "S"
    if atomic == 6:
        if _is_carbonyl_carbon(root, -1):
            return "acyl"
        if any(
            nbr.GetAtomicNum() == 7
            and mol.GetBondBetweenAtoms(root.GetIdx(), nbr.GetIdx()).GetBondType() == Chem.BondType.TRIPLE
            for nbr in root.GetNeighbors()
        ):
            return "cyano"
        return "acyclic_C"
    return "other"


def _extract_sub_fragment(mol, cut_bond, keep_atom_idx):
    try:
        pieces = Chem.FragmentOnBonds(mol, [cut_bond.GetIdx()], dummyLabels=[(0, 0)])
        frags = Chem.GetMolFrags(pieces, asMols=True, fragsMolAtomMapping=(mapping := []))
    except (ValueError, RuntimeError):
        return None
    for frag, atom_map in zip(frags, mapping):
        if keep_atom_idx in atom_map:
            for atom in frag.GetAtoms():
                if atom.GetAtomicNum() == 0:
                    atom.SetAtomMapNum(1)
            return Chem.MolToSmiles(frag, isomericSmiles=True, canonical=True)
    return None


def _carbon_rule_ok(rule_set, rule_id, carbons):
    rule = rule_set["l3_by_id"].get(rule_id)
    if not rule:
        return False
    c = rule.get("constraint") or {}
    low = int(c.get("min_carbons", 1))
    high = int(c.get("max_carbons", 6))
    return low <= carbons <= high


def _ring_rule_ok(rule_set, rule_id, ring_atoms):
    rule = rule_set["l3_by_id"].get(rule_id)
    if not rule:
        return False
    c = rule.get("constraint") or {}
    low = int(c.get("min_ring", 1))
    high = int(c.get("max_ring", 20))
    return low <= ring_atoms <= high


def _tier_for(family, value, rule_set=None):
    rs = rule_set or DEFAULT_COMPILED
    for low, high, rule_id in rs["tiers"].get(family, ()):
        if low <= value <= high:
            return rule_id
    return None


def _match_custom_rule(mol, rule_set, carbons, ring_atoms):
    for entry in rule_set["custom"]:
        if not mol.HasSubstructMatch(entry["query"]):
            continue
        c = entry.get("constraint") or {}
        if "min_carbons" in c and carbons < int(c["min_carbons"]):
            continue
        if "max_carbons" in c and carbons > int(c["max_carbons"]):
            continue
        if "min_ring" in c and ring_atoms < int(c["min_ring"]):
            continue
        if "max_ring" in c and ring_atoms > int(c["max_ring"]):
            continue
        return entry
    return None


def _classify_divalent(raw, smiles, rule_set):
    """Classify a two-port (divalent/bridging) fragment using '亚' nomenclature."""
    mol = _strip_regular_hydrogens(raw)
    if mol is None:
        return {
            "smiles": smiles,
            "kind": "divalent",
            "covered": False,
            "is_h": False,
            "reason": "二价片段化学价态无法校验，需人工确认。",
            "connection_mode": "other",
        }
    ports = [atom for atom in mol.GetAtoms() if atom.GetAtomicNum() == 0]
    if len(ports) != 2 or any(
        p.GetDegree() != 1 or p.GetBonds()[0].GetBondType() != Chem.BondType.SINGLE for p in ports
    ):
        return {
            "smiles": smiles,
            "kind": "divalent",
            "covered": False,
            "is_h": False,
            "reason": "多价/非单键桥接基团（应使用“亚”系命名，需人工确认范围与连接方向）。",
            "connection_mode": "other",
        }

    # Cap the second port with H and normalize first port to [*:1] to inspect the core.
    copy_mol = Chem.RWMol(mol)
    p1_idx, p2_idx = ports[0].GetIdx(), ports[1].GetIdx()
    copy_mol.GetAtomWithIdx(p1_idx).SetAtomMapNum(1)
    copy_mol.GetAtomWithIdx(p2_idx).SetAtomMapNum(UPPER_PORT)
    capped = join_branch(copy_mol.GetMol(), HYDROGEN[UPPER_PORT])
    if not capped:
        return {
            "smiles": smiles,
            "kind": "divalent",
            "covered": False,
            "is_h": False,
            "reason": "二价基团无法规范化，需人工确认“亚”系命名。",
            "connection_mode": "other",
        }
    base_info = classify_fragment(capped, rule_set=rule_set)
    l3_id = base_info.get("l3")
    l3_rule = rule_set["l3_by_id"].get(l3_id) if l3_id else None
    if base_info.get("covered") and l3_rule and l3_rule.get("divalent_name"):
        return {
            **base_info,
            "smiles": smiles,
            "kind": "divalent",
            "divalent": True,
        }
    return {
        "smiles": smiles,
        "kind": "divalent",
        "covered": False,
        "is_h": False,
        "reason": "复杂二价/桥接基团（应使用“亚”系命名，不在默认范围表，需人工确认）。",
        "connection_mode": "other",
    }


class _AttachedFragment(NamedTuple):
    """Structural facts shared by the single-port rules, independent of the rule table."""

    mol: Chem.Mol
    port: Chem.Atom
    root: Chem.Atom
    heavy: list[Chem.Atom]
    heavy_bonds: list[Chem.Bond]
    elements: set[int]
    atom_rings: tuple[tuple[int, ...], ...]
    total_carbons: int
    has_deuterium: bool
    all_single: bool


def _inspect_attachment(mol) -> _AttachedFragment | None:
    port = next(atom for atom in mol.GetAtoms() if atom.GetAtomicNum() == 0)
    # A separate component can contain heavy atoms even when this port only
    # touched hydrogen. Never infer an attachment across disconnected parts.
    if port.GetDegree() != 1:
        return None
    attach_bond = port.GetBonds()[0]
    root = port.GetNeighbors()[0]
    heavy = [atom for atom in mol.GetAtoms() if atom.GetAtomicNum() > 1]
    deuteriums = [atom for atom in mol.GetAtoms() if atom.GetAtomicNum() == 1 and atom.GetIsotope() == 2]
    has_deuterium = bool(deuteriums)
    elements = {atom.GetAtomicNum() for atom in heavy}
    heavy_bonds = [
        bond
        for bond in mol.GetBonds()
        if bond.GetBeginAtom().GetAtomicNum() > 1 and bond.GetEndAtom().GetAtomicNum() > 1
    ]
    all_single = attach_bond.GetBondType() == Chem.BondType.SINGLE and all(
        bond.GetBondType() == Chem.BondType.SINGLE for bond in heavy_bonds
    )
    atom_rings = mol.GetRingInfo().AtomRings()
    total_carbons = sum(1 for atom in heavy if atom.GetAtomicNum() == 6)
    return _AttachedFragment(
        mol=mol,
        port=port,
        root=root,
        heavy=heavy,
        heavy_bonds=heavy_bonds,
        elements=elements,
        atom_rings=atom_rings,
        total_carbons=total_carbons,
        has_deuterium=has_deuterium,
        all_single=all_single,
    )


def _category(
    l2,
    l3=None,
    *,
    measure=None,
    measure_unit=None,
    family=None,
    deuterated=False,
    special_group=None,
    reason="",
    element_name="",
    heteroatoms=None,
):
    return {
        "l2": l2,
        "l3": l3,
        "family": family,
        "measure": measure,
        "measure_unit": measure_unit,
        "deuterated": deuterated,
        "special_group": special_group,
        "reason": reason,
        "element_name": element_name,
        "heteroatoms": heteroatoms,
    }


def _carbon_category(rs, l2, rule_id, carbons, *, out_of_range, deuterated=False):
    """Keep the chemical family even when its carbon count falls outside the rule."""
    in_range = _carbon_rule_ok(rs, rule_id, carbons)
    return _category(
        l2,
        rule_id if in_range else None,
        measure=carbons,
        measure_unit="carbons",
        deuterated=deuterated,
        reason="" if in_range else out_of_range,
    )


def _fixed_group(fragment: _AttachedFragment):
    """Recognize unsubstituted heteroatoms, halogens and carbon-bound cyano."""
    root = fragment.root
    if len(fragment.heavy) == 1 and not fragment.has_deuterium:
        atomic = root.GetAtomicNum()
        if atomic in HALOGENS and root.GetFormalCharge() == 0:
            return _category("halogen", "halogen", element_name=HALOGEN_NAMES[atomic])
        if atomic == 8 and root.GetFormalCharge() == 0 and root.GetTotalNumHs() == 1:
            return _category("hydroxy", "hydroxy")
        if atomic == 7 and root.GetFormalCharge() == 0 and root.GetTotalNumHs() == 2:
            return _category("amino", "amino")
        if atomic == 16 and root.GetFormalCharge() == 0 and root.GetTotalNumHs() == 1:
            return _category("mercapto", "mercapto")

    if (
        len(fragment.heavy) == 2
        and not fragment.has_deuterium
        and root.GetAtomicNum() == 6
        and len(fragment.heavy_bonds) == 1
        and fragment.heavy_bonds[0].GetBondType() == Chem.BondType.TRIPLE
        and fragment.elements == {6, 7}
    ):
        return _category("cyano", "cyano")
    return None


def _sulfonyl_group(sub_info, rs):
    """Measure the branch remaining after cutting the sulfur bond."""
    if sub_info and sub_info.get("l2") in {"alkyl", "deuterated_alkyl"}:
        carbons = sub_info["measure"]
        return _carbon_category(
            rs,
            "alkylsulfonyl",
            "c1_6_alkylsulfonyl",
            carbons,
            out_of_range=f"烷基磺酰基的烷基部分含 {carbons} 个碳，超出规则库范围，需人工确认。",
            deuterated=sub_info.get("deuterated", False),
        )
    if sub_info and sub_info.get("l2") == "cycloalkyl":
        ring_n = sub_info["measure"]
        l3 = _tier_for("cycloalkylsulfonyl", ring_n, rs)
        reason = "" if l3 else f"环烷基磺酰基的环烷基含 {ring_n} 个碳，超出分档范围，需人工确认。"
        return _category(
            "cycloalkylsulfonyl",
            l3,
            measure=ring_n,
            measure_unit="ring_atoms",
            family="cycloalkylsulfonyl",
            reason=reason,
        )
    return _category(
        None,
        special_group="sulfonyl_other",
        reason="含非烷基/非环烷基的磺酰基（如芳基或杂环磺酰基），需人工确认上位类别。",
    )


def _directional_group(fragment: _AttachedFragment, rs):
    """Check the attachment side before broader N-, S- and C-linked families."""
    mol, port, root = fragment.mol, fragment.port, fragment.root
    if root.GetAtomicNum() == 7 and not root.IsInRing():
        for nbr in root.GetNeighbors():
            if nbr.GetIdx() == port.GetIdx():
                continue
            bond = mol.GetBondBetweenAtoms(root.GetIdx(), nbr.GetIdx())
            if nbr.GetAtomicNum() == 16 and bond.GetBondType() == Chem.BondType.DOUBLE:
                if any(_is_terminal_double_oxygen(s_nbr, nbr.GetIdx()) for s_nbr in nbr.GetNeighbors()):
                    return _category(
                        None,
                        special_group="sulfoximine",
                        reason="亚砜亚胺基（经N连接，不得与磺酰基混写），不在默认范围表，需人工确认。",
                    )
    if root.GetAtomicNum() == 16 and not root.IsInRing():
        double_os = [nbr for nbr in root.GetNeighbors() if _is_terminal_double_oxygen(nbr, root.GetIdx())]
        double_ns = [
            nbr
            for nbr in root.GetNeighbors()
            if nbr.GetAtomicNum() == 7
            and mol.GetBondBetweenAtoms(root.GetIdx(), nbr.GetIdx()).GetBondType() == Chem.BondType.DOUBLE
        ]
        if double_os and double_ns:
            return _category(
                None,
                special_group="sulfoximine",
                reason="亚砜亚胺基（经S连接，不得与磺酰基混写），不在默认范围表，需人工确认。",
            )
        if len(double_os) == 2 and root.GetDegree() == 4:
            double_o_idxs = {atom.GetIdx() for atom in double_os}
            other_nbrs = [
                nbr
                for nbr in root.GetNeighbors()
                if nbr.GetIdx() != port.GetIdx() and nbr.GetIdx() not in double_o_idxs
            ]
            if len(other_nbrs) == 1:
                sub_root = other_nbrs[0]
                cut_bond = mol.GetBondBetweenAtoms(root.GetIdx(), sub_root.GetIdx())
                if cut_bond.GetBondType() == Chem.BondType.SINGLE:
                    sub_smiles = _extract_sub_fragment(mol, cut_bond, sub_root.GetIdx())
                    sub_info = classify_fragment(sub_smiles, rule_set=rs) if sub_smiles else None
                    return _sulfonyl_group(sub_info, rs)

    if root.GetAtomicNum() == 7 and not root.IsInRing():
        if any(
            nbr.GetIdx() != port.GetIdx()
            and mol.GetBondBetweenAtoms(root.GetIdx(), nbr.GetIdx()).GetBondType() == Chem.BondType.SINGLE
            and _is_carbonyl_carbon(nbr, root.GetIdx())
            for nbr in root.GetNeighbors()
        ):
            return _category(
                None,
                special_group="amido",
                reason="酰氨基经N连接（不得写成酰基），不在默认范围表，需人工确认范围与连接方式。",
            )

    if root.GetAtomicNum() == 6 and not root.IsInRing() and _is_carbonyl_carbon(root, port.GetIdx()):
        return _category(
            None,
            special_group="acyl",
            measure=fragment.total_carbons,
            measure_unit="carbons",
            reason=f"酰基经羰基碳连接（碳数含羰基碳，共 {fragment.total_carbons} 碳），不在默认范围表，需人工确认。",
        )
    return None


def _acyclic_group(fragment: _AttachedFragment, rs):
    root = fragment.root
    elements = fragment.elements
    carbons = fragment.total_carbons
    if root.GetAtomicNum() == 6:
        if elements == {6}:
            if fragment.all_single:
                l2 = "deuterated_alkyl" if fragment.has_deuterium else "alkyl"
                return _carbon_category(
                    rs,
                    l2,
                    "c1_6_alkyl",
                    carbons,
                    out_of_range=f"烷基含 {carbons} 个碳，超出规则库范围，可在规则库放宽约束或人工确认。",
                    deuterated=fragment.has_deuterium,
                )
            bond_types = {bond.GetBondType() for bond in fragment.heavy_bonds}
            if Chem.BondType.TRIPLE in bond_types and Chem.BondType.DOUBLE not in bond_types:
                return _carbon_category(
                    rs,
                    "alkynyl",
                    "c2_6_alkynyl",
                    carbons,
                    out_of_range=f"炔基含 {carbons} 个碳，超出规则库范围，需人工确认。",
                )
            if Chem.BondType.DOUBLE in bond_types and Chem.BondType.TRIPLE not in bond_types:
                return _carbon_category(
                    rs,
                    "alkenyl",
                    "c2_6_alkenyl",
                    carbons,
                    out_of_range=f"烯基含 {carbons} 个碳，超出规则库范围，需人工确认。",
                )
        elif fragment.all_single and elements <= ({6} | HALOGENS) and carbons >= 1 and (elements & HALOGENS):
            return _carbon_category(
                rs,
                "haloalkyl",
                "c1_6_haloalkyl",
                carbons,
                out_of_range=f"卤代烷基含 {carbons} 个碳，超出规则库范围，需人工确认。",
                deuterated=fragment.has_deuterium,
            )

    if root.GetAtomicNum() == 8 and fragment.all_single and carbons >= 1:
        oxygen_count = sum(1 for atom in fragment.heavy if atom.GetAtomicNum() == 8)
        if oxygen_count == 1 and elements == {6, 8}:
            return _carbon_category(
                rs,
                "alkoxy",
                "c1_6_alkoxy",
                carbons,
                out_of_range=f"烷氧基的烷基部分含 {carbons} 个碳，超出规则库范围，需人工确认。",
                deuterated=fragment.has_deuterium,
            )
        if oxygen_count == 1 and elements <= ({6, 8} | HALOGENS) and (elements & HALOGENS):
            return _carbon_category(
                rs,
                "alkoxy",
                "c1_6_haloalkoxy",
                carbons,
                out_of_range=f"卤代烷氧基含 {carbons} 个碳，超出规则库范围，需人工确认。",
                deuterated=fragment.has_deuterium,
            )

    if root.GetAtomicNum() == 7 and fragment.all_single and carbons >= 1:
        nitrogen_count = sum(1 for atom in fragment.heavy if atom.GetAtomicNum() == 7)
        if nitrogen_count == 1 and elements == {6, 7}:
            return _carbon_category(
                rs,
                "alkylamino",
                "c1_6_alkylamino",
                carbons,
                out_of_range=f"烷氨基的烷基部分含 {carbons} 个碳，超出规则库范围，需人工确认。",
                deuterated=fragment.has_deuterium,
            )

    return _category(
        None,
        reason="含其他官能团或取代基的无环片段，建议拆分子变量或在规则库新增自定义规则。",
    )


def _ring_linker_group(fragment: _AttachedFragment, rs):
    """An amino linker can qualify only through a covered ring fragment."""
    mol, port, root = fragment.mol, fragment.port, fragment.root
    if root.GetAtomicNum() == 7:
        other_nbrs = [nbr for nbr in root.GetNeighbors() if nbr.GetIdx() != port.GetIdx()]
        if len(other_nbrs) == 1 and other_nbrs[0].IsInRing():
            ring_nbr = other_nbrs[0]
            cut_bond = mol.GetBondBetweenAtoms(root.GetIdx(), ring_nbr.GetIdx())
            if cut_bond.GetBondType() == Chem.BondType.SINGLE:
                sub_smiles = _extract_sub_fragment(mol, cut_bond, ring_nbr.GetIdx())
                sub_info = classify_fragment(sub_smiles, rule_set=rs) if sub_smiles else None
                if sub_info and sub_info.get("covered"):
                    sub_l2 = sub_info.get("l2")
                    ring_n = sub_info.get("measure")
                    if sub_l2 == "cycloalkyl":
                        l3 = _tier_for("cycloalkylamino", ring_n, rs)
                        return _category(
                            "cycloalkylamino",
                            l3,
                            measure=ring_n,
                            measure_unit="ring_atoms",
                            family="cycloalkylamino",
                        )
                    if sub_l2 == "heterocycle":
                        l3 = _tier_for("heterocyclylamino", ring_n, rs)
                        return _category(
                            "heterocyclylamino",
                            l3,
                            measure=ring_n,
                            measure_unit="ring_atoms",
                            family="heterocyclylamino",
                            heteroatoms=sub_info.get("heteroatoms"),
                        )
                    if sub_l2 == "heteroaryl":
                        l3 = _tier_for("heteroarylamino", ring_n, rs)
                        return _category(
                            "heteroarylamino",
                            l3,
                            measure=ring_n,
                            measure_unit="ring_atoms",
                            family="heteroarylamino",
                            heteroatoms=sub_info.get("heteroatoms"),
                        )
                    if sub_l2 == "carboaryl":
                        l3 = "c6_10_arylamino" if _ring_rule_ok(rs, "c6_10_arylamino", ring_n) else None
                        return _category(
                            "arylamino",
                            l3,
                            measure=ring_n,
                            measure_unit="ring_atoms",
                        )
    return _category(
        None,
        reason="经非环连接基连环系（如 -CH2-环 / -O-环），建议拆分子变量或按连接方式分句。",
    )


def _ring_system_group(fragment: _AttachedFragment, rs):
    """Count shared ring atoms once and distinguish benzo-fused and aromatic systems."""
    mol, atom_rings = fragment.mol, fragment.atom_rings
    ring_systems = _connected_ring_systems(atom_rings)
    heavy_indices = {atom.GetIdx() for atom in fragment.heavy}
    if len(ring_systems) != 1 or ring_systems[0] != heavy_indices:
        return _category(
            None,
            reason="环系带有未拆分的环外取代基或含多个独立环系，建议拆分子变量（如 Rxa）后再概括。",
        )

    ring_system = ring_systems[0]
    ring_atoms = len(ring_system)
    all_aromatic = all(mol.GetAtomWithIdx(i).GetIsAromatic() for i in ring_system)
    has_hetero = any(mol.GetAtomWithIdx(i).GetAtomicNum() != 6 for i in ring_system)
    hetero_stats = _ring_heteroatom_stats(mol, ring_system) if has_hetero else None

    benzo_size = _benzo_fused_heterocycle_size(mol, atom_rings)
    if benzo_size is not None:
        l3 = _tier_for("benzo_heterocycle", benzo_size, rs)
        reason = "" if l3 else f"苯并稠合杂环基的非苯环部分为 {benzo_size} 元，超出分档范围，需人工确认。"
        return _category(
            "benzo_heterocycle",
            l3,
            measure=benzo_size,
            measure_unit="ring_atoms",
            family="benzo_heterocycle",
            reason=reason,
            heteroatoms=hetero_stats,
        )

    if all_aromatic and has_hetero:
        l3 = _tier_for("heteroaryl", ring_atoms, rs)
        reason = "" if l3 else f"杂芳基为 {ring_atoms} 元，超出分档范围，需人工确认。"
        return _category(
            "heteroaryl",
            l3,
            measure=ring_atoms,
            measure_unit="ring_atoms",
            family="heteroaryl",
            reason=reason,
            heteroatoms=hetero_stats,
        )

    if all_aromatic and not has_hetero:
        l3 = "aryl_def" if _ring_rule_ok(rs, "aryl_def", ring_atoms) else None
        reason = "" if l3 else f"碳芳基含 {ring_atoms} 个环碳，超出规则库范围，需人工确认。"
        return _category(
            "carboaryl",
            l3,
            measure=ring_atoms,
            measure_unit="ring_atoms",
            reason=reason,
        )

    if has_hetero:
        l3 = _tier_for("heterocycle", ring_atoms, rs)
        reason = "" if l3 else f"杂环基为 {ring_atoms} 元，超出分档范围，需人工确认。"
        return _category(
            "heterocycle",
            l3,
            measure=ring_atoms,
            measure_unit="ring_atoms",
            family="heterocycle",
            reason=reason,
            heteroatoms=hetero_stats,
        )

    if fragment.all_single:
        l3 = _tier_for("cycloalkyl", ring_atoms, rs)
        reason = "" if l3 else f"环烷基含 {ring_atoms} 个环碳，超出分档范围，需人工确认。"
        return _category(
            "cycloalkyl",
            l3,
            measure=ring_atoms,
            measure_unit="ring_atoms",
            family="cycloalkyl",
            reason=reason,
        )

    return _category(None, reason="不饱和碳环（环烯基/部分不饱和碳环）不在默认范围表，需人工确认。")


def _structural_category(fragment: _AttachedFragment, rs):
    """Apply built-ins in order. An uncovered category is still a decision."""
    if fragment.port.GetBonds()[0].GetBondType() != Chem.BondType.SINGLE:
        return _category(None, reason="非单键连接片段（如双键/亚基），需人工确认上位表述。")

    fixed = _fixed_group(fragment)
    if fixed is not None:
        return fixed

    if any(atom.GetFormalCharge() != 0 for atom in fragment.heavy):
        return _category(
            None,
            reason="含形式电荷的基团（如硝基/季铵等），不在默认范围表，需人工确认。",
        )

    directional = _directional_group(fragment, rs)
    if directional is not None:
        return directional

    if not fragment.atom_rings:
        return _acyclic_group(fragment, rs)
    if not fragment.root.IsInRing():
        return _ring_linker_group(fragment, rs)
    return _ring_system_group(fragment, rs)


def classify_fragment(smiles, *, rule_set=None):
    """Classify a single (or divalent) substituent fragment SMILES into L2 / L3 / special / uncovered."""
    rs = rule_set or DEFAULT_COMPILED
    if not smiles:
        return {"smiles": smiles, "kind": "absent", "covered": True, "is_h": False}

    raw = _parse_fragment(smiles)
    if raw is None:
        return {
            "smiles": smiles,
            "kind": "invalid",
            "covered": False,
            "is_h": False,
            "reason": "片段结构无法解析，请人工核对。",
            "connection_mode": "other",
        }

    ports = [atom for atom in raw.GetAtoms() if atom.GetAtomicNum() == 0]
    if len(ports) > 1:
        if raw.GetNumHeavyAtoms() == 0 and len(ports) == 2:
            return {"smiles": smiles, "kind": "bond", "covered": True, "is_h": False}
        if len(ports) == 2:
            return _classify_divalent(raw, smiles, rs)
        return {
            "smiles": smiles,
            "kind": "divalent",
            "covered": False,
            "is_h": False,
            "reason": "多连接点桥接基团，需人工确认“亚”系命名与连接方向。",
            "connection_mode": "other",
        }
    if len(ports) != 1 or ports[0].GetDegree() != 1:
        return {
            "smiles": smiles,
            "kind": "invalid",
            "covered": False,
            "is_h": False,
            "reason": "片段连接点不唯一，需人工核对。",
            "connection_mode": "other",
        }

    raw_heavy = [atom for atom in raw.GetAtoms() if atom.GetAtomicNum() > 1]
    if not raw_heavy:
        nbr = ports[0].GetNeighbors()[0]
        if nbr.GetAtomicNum() == 1 and nbr.GetIsotope() == 2:
            return {
                "smiles": smiles,
                "kind": "deuterium",
                "covered": False,
                "is_h": False,
                "reason": "单原子氘（D），请在上位句中用“氘”或“任选被D取代”表述。",
                "connection_mode": "other",
            }
        return {"smiles": smiles, "kind": "hydrogen", "covered": True, "is_h": True}

    mol = _strip_regular_hydrogens(raw)
    fragment = _inspect_attachment(mol) if mol is not None else None
    if fragment is None:
        return {
            "smiles": smiles,
            "kind": "invalid",
            "covered": False,
            "is_h": False,
            "reason": "片段化学价态无法校验，请人工核对。",
            "connection_mode": "other",
        }

    mode = _connection_mode(mol, fragment.root, bool(fragment.atom_rings))
    category = _structural_category(fragment, rs)
    covered = category["l3"] is not None
    if not covered and rs["custom"]:
        carbons = fragment.total_carbons
        ring_atoms = len({idx for ring in fragment.atom_rings for idx in ring})
        custom = _match_custom_rule(mol, rs, carbons, ring_atoms)
        if custom:
            category = _category(
                custom["l2"],
                custom["id"],
                measure=carbons or ring_atoms or None,
                measure_unit="carbons" if carbons else None,
                deuterated=fragment.has_deuterium,
                heteroatoms=category["heteroatoms"],
            )
            covered = True

    return {
        "smiles": smiles,
        "kind": "substituent",
        "covered": covered,
        "is_h": False,
        **category,
        "connection_mode": mode,
    }
