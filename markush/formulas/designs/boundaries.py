"""Candidate core boundaries on the original representative, before port numbering."""
from rdkit import Chem

from markush.formulas.selection import selection_candidate


def cut_edges(mol, keep):
    return [b for b in mol.GetBonds() if (b.GetBeginAtomIdx() in keep) != (b.GetEndAtomIdx() in keep)]


def _extend(mol, selected):
    """An ordinary R cut cannot split a ring system or a multiple bond."""
    result = set(selected)
    todo = list(result)
    while todo:
        i = todo.pop()
        for bond in mol.GetAtomWithIdx(i).GetBonds():
            if not bond.IsInRing() and bond.GetBondType() == Chem.BondType.SINGLE:
                continue
            other = bond.GetOtherAtomIdx(i)
            if other not in result:
                result.add(other)
                todo.append(other)
    return result


def _parts(mol, selected):
    unseen = set(selected)
    while unseen:
        todo = [min(unseen)]
        unseen.remove(todo[0])
        part = set(todo)
        while todo:
            i = todo.pop()
            for a in mol.GetAtomWithIdx(i).GetNeighbors():
                j = a.GetIdx()
                if j in unseen:
                    part.add(j)
                    unseen.remove(j)
                    todo.append(j)
        yield part


def boundaries(mol, selection, lock=()):
    """Only offer connected, round-tripped cores. Never apply a repair or alter a lock."""
    pick, pins = set(selection), set(lock)
    whole = set(range(mol.GetNumAtoms()))
    if not (pick | pins) <= whole:
        raise ValueError("选区与基准图不符，请重新选择。")
    blocked = [dict(a=b.GetBeginAtomIdx(), b=b.GetEndAtomIdx(), reason="切断环系" if b.IsInRing() else "切到非单键")
               for b in cut_edges(mol, pick) if b.IsInRing() or b.GetBondType()!=Chem.BondType.SINGLE]
    issues = []
    if blocked:
        issues.append("、".join(f"{b['a']+1}—{b['b']+1} {b['reason']}" for b in blocked[:8]))
    if pins - pick:
        issues.append("选区未保留全部锁定原子。")
    if len(list(_parts(mol, pick))) > 1:
        issues.append("选区不连续，请一并选择中间连接段。")
    if pick == whole:
        issues.append("已选整图。请留出待替换片段，或直接指定 X 位。")
    options, checked = [], set()

    def offer(keep, label):
        key = tuple(sorted(keep))
        if key in checked or not keep or keep == whole or not pins <= keep or not keep & pick:
            return
        checked.add(key)
        try:
            core = selection_candidate(mol, keep, None)["core"]
        except (ValueError, RuntimeError):
            return
        options.append(dict(name=label, selected=list(key), core=core, added=sorted(keep-pick),
                            removed=sorted(pick-keep), cuts=[[b.GetBeginAtomIdx(), b.GetEndAtomIdx()]
                                                        for b in cut_edges(mol, keep)]))

    offer(pick, "按当前边界保留")
    inside = whole - _extend(mol, whole-pick)
    parts = sorted(_parts(mol, inside), key=lambda part: (-len(part), min(part)))
    for part in parts[:2]:
        if len(part) > 1:
            offer(part, "退到可切单键")
    if pick and pick != whole:
        offer(_extend(mol, pick | pins), "补全环系与相连多重键")
    # A common atom can be the first atom of a varying side chain. Compare
    # cutting at its inner neighbour without breaking the ring or a fixed site.
    for part in parts[:1]:
        ends = []
        for i in sorted(part-pins):
            atom = mol.GetAtomWithIdx(i)
            if atom.IsInRing() or atom.GetDegree()!=2 or atom.GetChiralTag():
                continue
            neighbours = [a.GetIdx() for a in atom.GetNeighbors() if a.GetIdx() in part]
            if len(neighbours)==1 and all(b.GetBondType()==Chem.BondType.SINGLE for b in atom.GetBonds()):
                ends.append(i)
        if ends and len(part)-len(ends) >= 3:
            offer(part-set(ends), "将边缘连接段一并作为取代基")
    return dict(blocked=blocked, issues=issues, options=options)
