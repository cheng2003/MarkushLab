"""Revision-bound subgraphs chosen by an editor, independent of assignment locks.

Locks follow input IDs through regrouping, never a mutable group name or drawing
index. Each child inherits its current parent, including restores. Every edit and
approval must continue to satisfy the graph constraints at the write boundary.
"""
from markush.errors import InvalidInput
import json

from rdkit import Chem

from markush.chemistry import (ATOM_VARIABLE, LINKED_R_VALUE, atom_variable_count, atom_variable_positions,
                        molecule, rebuild_molecule, site_display_name)
from markush.revisions.conflicts import Stage1Conflict
from markush.infrastructure.serialization import decode, encode, fingerprint
from markush.chem.term_semantics import absent_site


def for_revision(db, revision):
    if not revision or not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='stage1_structure_locks'").fetchone():
        return []
    row = db.execute("SELECT locks FROM stage1_structure_locks WHERE revision_id=?", (revision,)).fetchone()
    return decode(row["locks"]) if row else []


def _marked(group):
    mol = molecule(group["core"])
    if mol is None:
        raise InvalidInput("锁定的结构无法解析，请重新框选。")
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
        raise InvalidInput("请框选有效的骨架原子。")
    if not any(mol.GetAtomWithIdx(i).GetAtomicNum() > 1 for i in keep):
        raise InvalidInput("请把变量和连接它的骨架原子一起选中。")
    for i in keep:
        atom = mol.GetAtomWithIdx(i)
        if (atom.GetChiralTag() or not atom.GetAtomicNum()) and any(
                n.GetIdx() not in keep for n in atom.GetNeighbors()):
            raise InvalidInput("请一起框选立体中心或变量及其直接相邻的原子，以保留连接方向。")
    for bond in mol.GetBonds():
        ends = {bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()}
        if bond.GetStereo() and keep & ends and not (ends | set(bond.GetStereoAtoms())) <= keep:
            raise InvalidInput("请一起框选立体双键和标明其构型的相邻原子。")
    part = Chem.RWMol(mol)
    for i in sorted(set(range(mol.GetNumAtoms())) - keep, reverse=True):
        part.RemoveAtom(i)
    query = part.GetMol()
    if len(Chem.GetMolFrags(query)) != 1:
        raise InvalidInput("请框选一段连通的结构。多个区域可以依次锁定。")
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
        raise InvalidInput("图中有多处相同片段。请扩大选区，包含一个能区分位置的连接点。")
    atoms = _location(query, _marked(formula))
    if not atoms:
        raise Stage1Conflict("当前通式改变了锁定的选区，或该位置已无法唯一确定。请保留选区或取消本次锁定。")
    # Keep only the accepted drawing. A representative molecule or unsaved
    # canvas used to express intent must not travel in saved revision metadata.
    return dict(core=formula["core"], atoms=atoms, x_sites=atom_variable_count(formula),
                atom_choices=formula.get("atom_choices"))


def public(locks):
    return [{k: value for k, value in item.items() if not k.startswith("_")} for item in locks]


def _selected_values(core, indices, terms):
    # Two R sites on the same atom can swap their groups while keeping the
    # labelled full product identical. Protect the selected variable's value
    # separately, including a bridge, an explicit H or a vacant connection.
    sites = set()
    for idx in indices:
        atom = core.GetAtomWithIdx(idx)
        if number := atom.GetAtomMapNum():
            sites.add(("X" if atom.GetAtomicNum() else "R") + str(number))
    if not sites:
        return []
    values = []
    for term in terms:
        if match := ATOM_VARIABLE.fullmatch(term):
            if "X" + match[1] in sites:
                values.append(term)
        elif match := LINKED_R_VALUE.fullmatch(term):
            if match[1] in sites:
                values.append(match[1] + "=" + Chem.MolToSmiles(molecule(match[2])))
        elif number := absent_site(term):
            if f"R{number}" in sites:
                values.append(term)
        else:
            fragment = molecule(term)
            if any(not a.GetAtomicNum() and f"R{a.GetAtomMapNum()}" in sites for a in fragment.GetAtoms()):
                values.append(Chem.MolToSmiles(fragment))
    return sorted(values)


def _projection(group, core, indices, key):
    """Mark the selected real atoms in the fully reconstructed input.

    A retained phenyl at the *other* end of an unsymmetrical biphenyl can
    satisfy a core-only graph test. Comparing labelled full products admits
    symmetry-equivalent permutations but rejects such relocation.
    """
    selected = set(indices)
    roles = {}
    for idx in indices:
        atom = core.GetAtomWithIdx(idx)
        if atom.GetAtomicNum():
            ports = sorted(n.GetAtomMapNum() for n in atom.GetNeighbors()
                           if not n.GetAtomicNum() and n.GetIdx() in selected)
            roles[idx] = (atom.GetAtomMapNum(), *ports)
    labels = {role: i+1 for i, role in enumerate(sorted(set(roles.values())))}
    product = rebuild_molecule(group["core"], group["assignments"][key], trace=True,
                               x_sites=atom_variable_count(group), atom_choices=group.get("atom_choices"))
    seen = set()
    for atom in product.GetAtoms():
        idx = atom.GetIntProp("_lock_source_index") if atom.HasProp("_lock_source_index") else None
        if idx in roles:
            seen.add(idx)
            atom.SetAtomMapNum(labels[roles[idx]])
        else:
            atom.SetAtomMapNum(0)
    if seen != roles.keys():
        raise InvalidInput("无法追溯选区在原分子中的位置。")
    return [Chem.MolToSmiles(Chem.RemoveHs(product), canonical=True, isomericSmiles=True),
            _selected_values(core, indices, group["assignments"][key])]


def conflict(locks, groups, *, bind=False):
    if not locks:
        return None
    owners = {}
    for i, group in enumerate(groups):
        for key in group.get("assignments", {}):
            owners[key] = i if key not in owners else None
    marked = {}
    for slot, lock in enumerate(locks, 1):
        affected = {}
        locations = {}
        for key in lock["ids"]:
            affected.setdefault(owners.get(key), []).append(key)
        try:
            query = _query(lock["reference"])
            for index, keys in affected.items():
                if index is not None:
                    if index not in marked:
                        marked[index] = _marked(groups[index])
                    locations[index] = _location(query, marked[index])
                    if locations[index]:
                        continue
                return (f"涉及骨架锁 {slot} 的编号 {'、'.join(keys[:5])} 无法唯一保留原选区。"
                        "请保留锁定结构，或在「画通式拆整批」中先解除该锁。")
            if not bind and "_proof" not in lock:
                continue  # Staged until the user confirms which rows to apply.
            basis = fingerprint(encode([
                [groups[i]["core"], atom_variable_count(groups[i]), groups[i].get("atom_choices"),
                 [(key, groups[i]["assignments"][key]) for key in keys]]
                for i, keys in affected.items()]))
            if lock.get("_basis") == basis and lock.get("_proof"):
                continue
            proof = fingerprint(encode([
                _projection(groups[owners[key]], marked[owners[key]], locations[owners[key]], key)
                for key in lock["ids"]]))
            if lock.get("_proof", proof) != proof:
                return (f"骨架锁 {slot} 在原分子中的位置或取值发生了变化。"
                        "请保留原来的结构区域，或在「画通式拆整批」中先解除该锁。")
            if bind:
                lock.update(_basis=basis, _proof=proof)
        except (ValueError, RuntimeError, OverflowError):
            return "无法核对锁定结构，请返回原稿检查连接位置。"
    return None


def inherit(db, revision, parent, groups, *, add=None, release=None):
    from markush.storage import uid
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
    if reason := conflict(locks, groups, bind=True):
        raise Stage1Conflict(reason)
    if locks:
        db.execute("INSERT INTO stage1_structure_locks VALUES (?,?)", (revision, encode(locks)))
