"""Validate attachment ports and parse linked substituent values."""
from markush.errors import InvalidInput
from collections import defaultdict
from itertools import count
from .term_semantics import vacant_endpoint
from rdkit import Chem, rdBase
from .inputs import molecule
from .sites import (
    LINKED_R_VALUE, atom_variable_positions, validate_core_components, site_display_name,
    serialize_draft_mol, read_molfile_with_custom_labels, draft_smiles_molecule,
    draft_attachment_atoms, validate_draft_site_names,
)


def has_aromatic_port(core):
    return any(atom.GetAtomicNum() == 0 and any(b.GetIsAromatic() for b in atom.GetBonds())
               for atom in core.GetAtoms())


def cut_form(core):
    """Choose explicit orders before opening an aromatic ring. Keep the source and indices intact."""
    if not has_aromatic_port(core):
        return core
    explicit = Chem.Mol(core)
    try:
        Chem.Kekulize(explicit, clearAromaticFlags=True)
    except (ValueError, RuntimeError) as exc:
        raise InvalidInput("无法为环内变量确定单、双键，请检查环内键型及杂原子。") from exc
    return explicit


def linked_r_layout(core):
    """Identify the numbered attachment ends for each R symbol with explicit links."""
    linked = {atom.GetIdx() for atom in core.GetAtoms() if atom.GetAtomicNum() == 0
              and (atom.GetDegree() > 1 or any(neighbor.GetAtomicNum() == 0 for neighbor in atom.GetNeighbors()))}
    if not linked:
        return {}
    draft_attachment_atoms(core)
    if not any(atom.GetAtomicNum() for atom in core.GetAtoms()):
        raise InvalidInput("相连 R 位的通式须包含接回的骨架原子。")
    core = cut_form(core)
    reserved = {atom.GetAtomMapNum() for atom in core.GetAtoms()}
    unused = (number for number in count(1) if number not in reserved)
    layout = defaultdict(list)
    for bond in core.GetBonds():
        ends = (bond.GetBeginAtom(), bond.GetEndAtom())
        variables = [atom for atom in ends if atom.GetIdx() in linked]
        if not variables:
            continue
        variable = variables[0]
        # Keep the original R number for a sole connection back to the scaffold.
        external = len(variables) == 1 and sum(a.GetAtomicNum() != 0 for a in variable.GetNeighbors()) == 1
        port = variable.GetAtomMapNum() if external else next(unused)
        for variable in variables:
            other = bond.GetOtherAtom(variable)
            layout[f"R{variable.GetAtomMapNum()}"].append({
                "port": port, "bond_index": bond.GetIdx(), "bond_type": str(bond.GetBondType()),
                "target": f"R{other.GetAtomMapNum()}" if not other.GetAtomicNum() else "骨架",
                "atom_index": other.GetIdx() if other.GetAtomicNum() else None,
            })
    return dict(sorted(layout.items(), key=lambda item: int(item[0][1:])))


def linked_scaffold_notes(core):
    try:
        layout = linked_r_layout(core)
    except ValueError:
        return {}
    notes = defaultdict(list)
    for ports in layout.values():
        anchors = [port for port in ports if port["atom_index"] is not None]
        if len(anchors) > 1:
            for anchor in anchors:
                notes[anchor["atom_index"]].append(str(anchor["port"]))
    return {index: ",".join(numbers) for index, numbers in notes.items()}


def split_linked_r_values(parts):
    values, remaining = {}, []
    for part in parts:
        if match := LINKED_R_VALUE.fullmatch(part):
            site, value = match.groups()
            if site in values:
                raise ValueError(f"同一整组组合中重复定义 {site}。")
            values[site] = value
        else:
            remaining.append(part)
    return values, remaining


def linked_r_outer_bonds(core, layout):
    return {atom.GetAtomMapNum(): str(atom.GetBonds()[0].GetBondType()) for atom in core.GetAtoms()
            if not atom.GetAtomicNum() and atom.GetDegree() == 1 and f"R{atom.GetAtomMapNum()}" not in layout}


DIRECT_BONDS = {Chem.BondType.SINGLE: "单键", Chem.BondType.DOUBLE: "双键", Chem.BondType.TRIPLE: "三键"}


def direct_bond_type(fragment):
    if (fragment.GetNumAtoms() == 2 and fragment.GetNumBonds() == 1
            and all(not atom.GetAtomicNum() for atom in fragment.GetAtoms())):
        order = fragment.GetBondWithIdx(0).GetBondType()
        if order in DIRECT_BONDS:
            return order
    return None


class LinkedValueMismatch(ValueError):
    """A proposed cut violates the declared port schema, not an engine failure."""


def validate_linked_r_values(layout, values, outer_bonds):
    if missing := layout.keys() - values.keys():
        raise LinkedValueMismatch(f"请定义 {'、'.join(sorted(missing))} 的取值和连接端点。")
    if extra := values.keys() - layout.keys():
        raise LinkedValueMismatch(f"通式没有 {'、'.join(sorted(extra))} 的相连变量。")
    fragments = {}
    for site, ports in layout.items():
        fragment = molecule(values[site])
        if not fragment or len(Chem.GetMolFrags(fragment)) != 1:
            raise LinkedValueMismatch(f"{site} 的取值须为一个有效的连续片段。")
        expected = {entry["port"]: entry["bond_type"] for entry in ports}
        atoms = draft_attachment_atoms(fragment)
        if expected.keys() - atoms.keys() or any(atom.GetDegree() != 1 for atom in atoms.values()):
            names = "、".join(f"[*:{port}]" for port in expected)
            raise LinkedValueMismatch(f"{site} 的片段须各有一个 {names} 连接端点。")
        if direct_bond_type(fragment) in (Chem.BondType.DOUBLE, Chem.BondType.TRIPLE):
            # A direct bond is the entire value between two fixed scaffold
            # atoms. Never overwrite a prescribed multiple bond or a chain join.
            if (len(ports) != 2 or any(p["atom_index"] is None or p["bond_type"] != "SINGLE" for p in ports)):
                raise LinkedValueMismatch(f"{site} 的可变键需连接两个固定骨架原子，且不得改写预设键型。")
            fragments[site] = fragment
            continue
        for port, atom in atoms.items():
            bond = expected.get(port, outer_bonds.get(port))
            if bond is None:
                raise LinkedValueMismatch(f"{site} 的 [*:{port}] 端点在通式中没有对应连接。")
            if str(atom.GetBonds()[0].GetBondType()) != bond:
                raise LinkedValueMismatch(f"{site} 的 [*:{port}] 端点键型与通式不一致。")
        fragments[site] = fragment
    return fragments


def cut_linked_r_sites(core, layout, *, vacant=(), atom_choices=None, vacancy_source=None):
    # Atom indices are unchanged by kekulization and FragmentOnBonds. Check
    # aromatic N before the cut and delete its vacant leaves with the dummies.
    if len(set(vacant)) != len(vacant):
        raise ValueError("同一 R 位重复声明不存在。")
    source = core if vacancy_source is None else vacancy_source
    remove = {vacant_endpoint(source, n, atom_choices).GetIdx() for n in vacant}
    core = cut_form(core)
    cuts = {entry["bond_index"]: entry["port"] for ports in layout.values() for entry in ports}
    # Cutting the existing bonds preserves stereochemistry around the scaffold atoms.
    scaffold = Chem.RWMol(Chem.FragmentOnBonds(core, list(cuts), dummyLabels=[(port, port) for port in cuts.values()]))
    linked_sites = {int(site[1:]) for site in layout}
    for atom in core.GetAtoms():
        if atom.GetAtomicNum() == 0 and atom.GetAtomMapNum() in linked_sites:
            index = atom.GetIdx()
            remove.add(index)
            remove.update(neighbor.GetIdx() for neighbor in scaffold.GetAtomWithIdx(index).GetNeighbors())
    for atom in scaffold.GetAtoms():
        if atom.GetIdx() >= core.GetNumAtoms() and atom.GetIdx() not in remove:
            atom.SetAtomMapNum(atom.GetIsotope())
            atom.SetIsotope(0)
    for index in sorted(remove, reverse=True):
        scaffold.RemoveAtom(index)
    result = scaffold.GetMol()
    with rdBase.BlockLogs():
        if Chem.SanitizeMol(result, catchErrors=True):
            raise ValueError("相连 R 位切分后无法保留有效的骨架连接。")
    return result


def validate_draft_structure(original, replacement, *, core=False, x_sites=0, atom_choices=None,
                             replacement_format="smiles", allow_drop_x=False):
    """Keep existing attachment references and allow drawings with variable definitions pending."""
    before = molecule(original)
    if replacement_format == "molfile":
        original_isotopes = ({atom.GetAtomMapNum(): atom.GetIsotope()
                              for atom in before.GetAtoms() if atom.GetAtomicNum() == 0}
                             if before else {})
        after = read_molfile_with_custom_labels(replacement, original_isotopes=original_isotopes, auto_number=core)
    else:
        after = draft_smiles_molecule(replacement, auto_number=core)
    if not before or not after or not after.GetNumAtoms():
        raise InvalidInput("请绘制有效的结构。")
    effective_x_sites = x_sites
    if core:
        validate_core_components(after)
        mapped = [a.GetAtomMapNum() for a in after.GetAtoms() if a.GetAtomMapNum() and a.GetAtomicNum()]
        if allow_drop_x and x_sites and not mapped:
            effective_x_sites = 0
        elif sorted(mapped) != list(range(1, x_sites + 1)):
            if allow_drop_x and x_sites:
                raise InvalidInput("请保留全部原有骨架 X 位，或清除全部 X 标记以改用普通通式。")
            raise InvalidInput("请保留原有的 X 位编号。")
        if effective_x_sites:
            atom_variable_positions(after, effective_x_sites, atom_choices=atom_choices)
    elif len(Chem.GetMolFrags(after)) != 1:
        raise InvalidInput("取代基须为一个连续的片段。")
    sites = draft_attachment_atoms(before)
    updated_sites = draft_attachment_atoms(after)
    if not core and not sites:
        raise InvalidInput("取代基缺少与原通式连接的 R 位。")
    if not core and (missing := sites.keys() - updated_sites.keys()):
        names = "、".join(f"R{site}" for site in sorted(missing))
        raise InvalidInput(f"修改后的结构必须保留原有的连接端点编号。当前缺少 {names}。")
    if core:
        validate_draft_site_names(updated_sites, effective_x_sites)
    for site, atom in sites.items():
        if site not in updated_sites:
            continue
        if not core and atom.GetDegree() == 1 and atom.GetBonds()[0].GetBondType() not in {
                bond.GetBondType() for bond in updated_sites[site].GetBonds()}:
            raise InvalidInput(f"请保留 {site_display_name(atom)} 原有连接端点的键型。")
    edited = serialize_draft_mol(after) if core else Chem.MolToSmiles(after)
    if len(edited) > 4000:
        raise InvalidInput("修改后的结构超出 SMILES 长度限制。")
    before_text = serialize_draft_mol(before) if core else Chem.MolToSmiles(before)
    if before_text == edited:
        raise InvalidInput("修改前后是同一个结构。")
    return edited
