"""Revision-bound subgraphs chosen by an editor, independent of assignment locks.

Locks follow input IDs through regrouping, never a mutable group name or drawing
index. Each child inherits its current parent, including restores. Every edit and
approval must continue to satisfy the graph constraints at the write boundary.
"""
import json

from rdkit import Chem

from .chemistry import atom_variable_count, atom_variable_positions, molecule, site_display_name
from .stage1_changes import Stage1Conflict
from .storage import decode, encode, uid


def for_revision(db, revision):
    if not revision or not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='stage1_structure_locks'").fetchone():
        return []
    row = db.execute("SELECT locks FROM stage1_structure_locks WHERE revision_id=?", (revision,)).fetchone()
    return decode(row["locks"]) if row else []


def _marked(group):
    mol = molecule(group["core"])
    if mol is None:
        raise ValueError("锁定的结构无法解析，请重新框选。")
    choices = group.get("atom_choices") or {}
    count = atom_variable_count(group)
    atom_variable_positions(mol, count, atom_choices=choices or None)
    for atom in mol.GetAtoms():
        number = atom.GetAtomMapNum()
        if atom.GetAtomicNum():
            domain = sorted(choices.get(f"X{number}", ["CH", "N"])) if 0 < number <= count else []
            site = [number, domain]
        else:
            site = [number, site_display_name(atom), atom.GetDegree()]
        # A mapped X, a dummy port and an ordinary atom are never interchangeable.
        signature = [atom.GetAtomicNum(), atom.GetIsotope(), atom.GetFormalCharge(), atom.GetIsAromatic(),
                     atom.GetNumRadicalElectrons(), bool(atom.GetChiralTag()), site]
        atom.SetProp("_structure_lock", json.dumps(signature))
    return mol


def _query(reference):
    mol = _marked(reference)
    keep = set(reference["atoms"])
    if not keep or len(keep) != len(reference["atoms"]) or not keep <= set(range(mol.GetNumAtoms())):
        raise ValueError("请框选有效的骨架原子。")
    if not any(mol.GetAtomWithIdx(i).GetAtomicNum() > 1 for i in keep):
        raise ValueError("请把变量和连接它的骨架原子一起选中。")
    for i in keep:
        atom = mol.GetAtomWithIdx(i)
        if (atom.GetChiralTag() or not atom.GetAtomicNum()) and any(
                n.GetIdx() not in keep for n in atom.GetNeighbors()):
            raise ValueError("请一起框选立体中心或变量及其直接相邻的原子，以保留连接方向。")
    for bond in mol.GetBonds():
        ends = {bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()}
        if bond.GetStereo() and keep & ends and not (ends | set(bond.GetStereoAtoms())) <= keep:
            raise ValueError("请一起框选立体双键和标明其构型的相邻原子。")
    part = Chem.RWMol(mol)
    for i in sorted(set(range(mol.GetNumAtoms())) - keep, reverse=True):
        part.RemoveAtom(i)
    query = part.GetMol()
    if len(Chem.GetMolFrags(query)) != 1:
        raise ValueError("请框选一段连通的结构。多个区域可以依次锁定。")
    return query


def _location(query, target):
    params = Chem.SubstructMatchParameters()
    params.useChirality = True
    params.atomProperties = ["_structure_lock"]
    params.maxMatches = 2
    params.uniquify = True

    def induced(mol, indices):
        # Reject an extra bond between selected atoms, even if a non-induced
        # substructure search could still match the original open path.
        subset = set(indices)
        return sum(b.GetBeginAtomIdx() in subset and b.GetEndAtomIdx() in subset
                   for b in mol.GetBonds()) == query.GetNumBonds()

    params.setExtraFinalCheck(induced)
    matches = target.GetSubstructMatches(query, params)
    return sorted(matches[0]) if len(matches) == 1 else []


def validate(reference, formula):
    """A selection must already be unambiguous before it can become a constraint."""
    query = _query(reference)
    if _location(query, _marked(reference)) != sorted(reference["atoms"]):
        raise ValueError("图中有多处相同片段。请扩大选区，包含一个能区分位置的连接点。")
    atoms = _location(query, _marked(formula))
    if not atoms:
        raise Stage1Conflict("当前通式改变了锁定的选区，或该位置已无法唯一确定。请保留选区或取消本次锁定。")
    # Keep only the accepted drawing. A representative molecule or unsaved
    # canvas used to express intent must not travel in saved revision metadata.
    return dict(core=formula["core"], atoms=atoms, x_sites=atom_variable_count(formula),
                atom_choices=formula.get("atom_choices"))


def conflict(locks, groups):
    if not locks:
        return None
    owners = {}
    for i, group in enumerate(groups):
        for key in group.get("assignments", {}):
            owners[key] = i if key not in owners else None
    marked = {}
    for slot, lock in enumerate(locks, 1):
        affected = {}
        for key in lock["ids"]:
            affected.setdefault(owners.get(key), []).append(key)
        try:
            query = _query(lock["reference"])
            for index, keys in affected.items():
                if index is not None:
                    if index not in marked:
                        marked[index] = _marked(groups[index])
                    if _location(query, marked[index]):
                        continue
                return (f"涉及骨架锁 {slot} 的编号 {'、'.join(keys[:5])} 无法唯一保留原选区。"
                        "请保留锁定结构，或在「画通式拆整批」中先解除该锁。")
        except (ValueError, RuntimeError, OverflowError):
            return "无法核对锁定结构，请返回原稿检查连接位置。"
    return None


def inherit(db, revision, parent, groups, *, add=None, release=None):
    locks = for_revision(db, parent)
    if release:
        remaining = [item for item in locks if item["id"] != release]
        if len(remaining) != len(locks) - 1:
            raise Stage1Conflict("骨架锁已变化，请重新载入当前版本。")
        locks = remaining
    if add:
        for item in add:
            if not item["ids"]:
                raise Stage1Conflict("请先选择能按本通式回拼的分子，再保存选区。")
            if not any(old["reference"] == item["reference"] and set(item["ids"]) <= set(old["ids"])
                       for old in locks):
                locks.append(dict(item, id=uid(), source_revision=revision))
        if len(locks) > 16:
            raise Stage1Conflict("当前版本最多保留 16 处骨架锁，请合并相邻选区。")
    if reason := conflict(locks, groups):
        raise Stage1Conflict(reason)
    if locks:
        db.execute("INSERT INTO stage1_structure_locks VALUES (?,?)", (revision, encode(locks)))
