"""Parse fragment templates, construct attachment queries and rejoin branches."""

from markush.errors import InvalidInput
from collections import defaultdict
from functools import lru_cache
import re

from rdkit import Chem, rdBase
from rdkit.Chem import rdqueries

from markush.chem.branches import UPPER_PORT, canonical, join_branch
from markush.chemistry import (
    ASSIGNMENT_TERM,
    custom_variable_label,
    draft_attachment_atoms,
    draft_smiles_molecule,
    molecule,
    read_molfile_with_custom_labels,
)

_smiles_params = Chem.SmilesParserParams()
_smiles_params.removeHs = False


@lru_cache(maxsize=128)
def _hydrogen(port):
    return Chem.MolFromSmiles(f"[H][*:{port}]", _smiles_params)


def _read_template_mol(template_input, replacement_format="molfile"):
    if replacement_format == "molfile":
        mol = read_molfile_with_custom_labels(template_input, auto_number=False)
        if mol is None or not mol.GetNumAtoms():
            raise InvalidInput("请绘制有效的片段模板结构。")
        return mol
    mol = draft_smiles_molecule(template_input, auto_number=False)
    if mol is None or not mol.GetNumAtoms():
        raise InvalidInput("请提供有效的片段模板 SMILES。")
    return mol


def molfile_to_mapped_smiles(molfile):
    """Convert a Ketcher V3000/V2000 molfile with R-group labels to mapped SMILES."""
    mol = _read_template_mol(molfile, replacement_format="molfile")
    with rdBase.BlockLogs():
        if Chem.SanitizeMol(mol, catchErrors=True):
            raise InvalidInput("结构化学价态有误，请检查绘制内容。")
    for atom in mol.GetAtoms():
        if atom.GetAtomicNum() == 0 and atom.HasProp("atomLabel"):
            atom.ClearProp("atomLabel")
    cleaned = Chem.RemoveHs(mol)
    return canonical(cleaned)


def parse_fragment_template(
    original_smiles,
    template_input,
    *,
    replacement_format="molfile",
    return_labels=False,
):
    """Validate the parent attachment and derive child positions from the drawing."""
    before = molecule(original_smiles)
    if before is None or not before.GetNumAtoms():
        raise InvalidInput("原片段结构无法解析。")
    before_sites = draft_attachment_atoms(before)
    if len(before_sites) != 1:
        raise InvalidInput("目前仅支持对单个 R 位的取代基拆分子 R 位，暂不支持跨多 R 位的桥接基团。")
    site, before_atom = next(iter(before_sites.items()))
    expected_bond = before_atom.GetBonds()[0].GetBondType()

    after = _read_template_mol(template_input, replacement_format=replacement_format)
    if len(Chem.GetMolFrags(after)) != 1:
        raise InvalidInput("拆分模板须为一个连续的片段骨架。")

    mother_candidates = []
    sub_candidates = []
    for atom in after.GetAtoms():
        if atom.GetAtomicNum() != 0:
            continue
        if atom.GetDegree() != 1:
            raise InvalidInput("每个连接端点或子 R 位只能以单条键连在骨架原子上。")
        neighbor = atom.GetNeighbors()[0]
        if neighbor.GetAtomicNum() == 0:
            raise InvalidInput("请至少保留 1 个与原连接端相连的骨架原子，再引出子 R 位。")
        label = atom.GetAtomMapNum()
        if label == site:
            mother_candidates.append(atom)
        else:
            sub_candidates.append((label, atom))

    if not mother_candidates:
        raise InvalidInput(f"请保留原有的连接端（波浪线，对应 R{site}），不要删除它。")
    if len(mother_candidates) > 1:
        suggestion = 1 if site != 1 else 2
        raise InvalidInput(
            f"新增的子 R 位编号不能与原连接端 R{site} 重复，请改选其他编号（例如 R{suggestion}）。"
        )

    mother_atom = mother_candidates[0]
    if mother_atom.GetBonds()[0].GetBondType() != expected_bond:
        raise InvalidInput(f"连接回 R{site} 的波浪线键型必须与原片段一致。")

    if not sub_candidates:
        raise InvalidInput(
            "请在要拆分的位置至少放置 1 个新的子 R 位（例如用左侧 R-Group 工具放置 R1、R2 等）。"
        )
    if after.GetNumHeavyAtoms() < 1:
        raise InvalidInput("模板中至少须保留 1 个骨架原子。")

    seen_labels = set()
    seen_custom_names = set()
    for label, sub_atom in sub_candidates:
        custom = custom_variable_label(sub_atom)
        if custom:
            if custom in seen_custom_names:
                raise InvalidInput(f"新增的子变量名 {custom} 重复，请为每个拆分支链使用不同的变量名。")
            seen_custom_names.add(custom)
        if label > 0:
            if label in seen_labels:
                raise InvalidInput(f"新增的子 R 位编号 R{label} 重复，请为每个拆分支链使用不同的 R 编号。")
            seen_labels.add(label)

    # Sort labeled sub-sites by R number first, then unlabeled dummies by atom index.
    sub_candidates.sort(key=lambda item: (item[0] == 0, item[0], item[1].GetIdx()))
    custom_names = [
        (lbl if (lbl := custom_variable_label(sub_atom)) and not re.fullmatch(r"R[1-9]\d*", lbl) else None)
        for _, sub_atom in sub_candidates
    ]

    editable = Chem.Mol(after)
    for atom in editable.GetAtoms():
        if atom.HasProp("atomLabel"):
            atom.ClearProp("atomLabel")
        if atom.GetAtomicNum() == 0:
            atom.SetIsotope(0)
            atom.SetAtomMapNum(0)
    editable.GetAtomWithIdx(mother_atom.GetIdx()).SetAtomMapNum(1)
    for offset, (_, sub_atom) in enumerate(sub_candidates):
        editable.GetAtomWithIdx(sub_atom.GetIdx()).SetAtomMapNum(UPPER_PORT + offset)

    with rdBase.BlockLogs():
        if Chem.SanitizeMol(editable, catchErrors=True):
            raise InvalidInput("拆分模板的化学价态有误，请检查结构。")
    if return_labels:
        drawn_names = [
            custom_variable_label(atom) or (f"R{port}" if port else None) for port, atom in sub_candidates
        ]
        return (
            site,
            canonical(Chem.RemoveHs(editable)),
            len(sub_candidates),
            custom_names,
            drawn_names,
        )
    return site, canonical(Chem.RemoveHs(editable)), len(sub_candidates)


def rejoin_template(template_scaffold, branches):
    """Reassemble a normalized template scaffold and its sub-variable branches."""
    rebuilt = template_scaffold
    for port, branch in enumerate(branches, UPPER_PORT):
        if branch is not None and not branch.strip():
            return None
        piece = molecule(branch) if branch is not None else _hydrogen(port)
        if piece is None or [a.GetAtomMapNum() for a in piece.GetAtoms() if not a.GetAtomicNum()] != [port]:
            return None
        rebuilt = join_branch(molecule(rebuilt), piece)
        if not rebuilt:
            return None
    return rebuilt


def child_ownership_query(definition):
    """Keep each branch's provenance through zipping, including explicit terminal H."""
    combined = molecule(definition["scaffold"])
    for port, value in enumerate(definition["values"], UPPER_PORT):
        branch = Chem.Mol(_hydrogen(port)) if value["kind"] == "hydrogen" else molecule(value["value"])
        for atom in branch.GetAtoms():
            if atom.GetAtomicNum():
                atom.SetProp(ASSIGNMENT_TERM, value["name"])
        combined = Chem.CombineMols(combined, branch)
    with rdBase.BlockLogs():
        joined = Chem.molzip(combined)
        if joined is None or Chem.SanitizeMol(joined, catchErrors=True):
            return None
    return joined


def build_template_query(template_mol, sub_count):
    sub_ports = set(range(UPPER_PORT, UPPER_PORT + sub_count))
    mother_idx = None
    mother_neighbor_old = None
    mother_bond_type = None
    removed_dummies = []
    anchor_ports_old = defaultdict(list)

    for atom in template_mol.GetAtoms():
        if atom.GetAtomicNum() != 0:
            continue
        port = atom.GetAtomMapNum()
        if port == 1:
            mother_idx = atom.GetIdx()
            bond = atom.GetBonds()[0]
            mother_neighbor_old = bond.GetOtherAtomIdx(mother_idx)
            mother_bond_type = bond.GetBondType()
        elif port in sub_ports:
            bond = atom.GetBonds()[0]
            anchor_old = bond.GetOtherAtomIdx(atom.GetIdx())
            anchor_ports_old[anchor_old].append((port, bond.GetBondType()))
            removed_dummies.append(atom.GetIdx())

    rw = Chem.RWMol(template_mol)
    removed_set = set(removed_dummies)
    index_map = {}
    new_idx = 0
    for old_idx in range(template_mol.GetNumAtoms()):
        if old_idx not in removed_set:
            index_map[old_idx] = new_idx
            new_idx += 1

    for idx in sorted(removed_dummies, reverse=True):
        rw.RemoveAtom(idx)

    q_mother = index_map[mother_idx]
    q_mother_neighbor = index_map[mother_neighbor_old]
    anchor_ports = {index_map[old]: sorted(ports) for old, ports in anchor_ports_old.items()}

    # Replace mother dummy with a strict dummy-atom query and relax valence on anchors.
    dummy_query = rdqueries.AtomNumEqualsQueryAtom(0)
    rw.ReplaceAtom(q_mother, dummy_query)
    for q_idx in range(rw.GetNumAtoms()):
        atom = rw.GetAtomWithIdx(q_idx)
        atom.SetAtomMapNum(0)
        if q_idx in anchor_ports:
            atom.SetChiralTag(Chem.ChiralType.CHI_UNSPECIFIED)
            atom.SetNumExplicitHs(0)

    query = rw.GetMol()
    query.UpdatePropertyCache(strict=False)
    Chem.FastFindRings(query)
    query_bonds = {
        (
            min(b.GetBeginAtomIdx(), b.GetEndAtomIdx()),
            max(b.GetBeginAtomIdx(), b.GetEndAtomIdx()),
        ): b.GetBondType()
        for b in query.GetBonds()
    }
    return (
        query,
        q_mother,
        q_mother_neighbor,
        mother_bond_type,
        anchor_ports,
        query_bonds,
    )
