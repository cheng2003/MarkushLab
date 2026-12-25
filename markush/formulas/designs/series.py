"""Local extensions of a proven R boundary. Source indices never address a canonicalized drawing."""
from collections import Counter
from time import monotonic

from rdkit import Chem

from markush.chemistry import molecule, validated_formula_smiles, x1_atom
from markush.formulas.selection import selection_candidate, split_selection
from markush.revisions.conflicts import Stage1Conflict
from .boundaries import cut_edges
from .sites import terminal_double_bond


def domain(atom):
    if x1_atom(atom):
        return ["CH", "N"]
    if (atom.GetAtomicNum() in (8, 16) and not atom.GetTotalNumHs()
            and not atom.GetFormalCharge() and not atom.GetIsotope() and not atom.GetChiralTag()
            and not atom.GetNumRadicalElectrons()
            and (terminal_double_bond(atom) or atom.GetDegree()==2 and
                 (atom.GetIsAromatic() or all(b.GetBondType()==Chem.BondType.SINGLE for b in atom.GetBonds())))):
        return ["O", "S"]
    raise ValueError("该原子尚不能安全地设为 X。可在画布中手动定义取值。")


def _query(mol, keep, fixed):
    """A permissive locator only. Each result must still pass the exact full-batch solver."""
    order = sorted(keep)
    q = Chem.RWMol(mol)
    for i in reversed(range(mol.GetNumAtoms())):
        if i not in keep:
            q.RemoveAtom(i)
    possible = set()
    for k, i in enumerate(order):
        a = mol.GetAtomWithIdx(i)
        if i in fixed:
            continue
        try:
            options = domain(a)
        except ValueError:
            continue
        possible.add(i)
        pattern = "c,n" if "CH" in options else "o,s" if a.GetIsAromatic() else "O,S"
        q.ReplaceAtom(k, Chem.AtomFromSmarts(f"[{pattern};{'R' if a.IsInRing() else '!R'}]"))
    return q.GetMol(), order, possible


def _observations(mol, target, query, order, possible, lock):
    matches = target.GetSubstructMatches(query, uniquify=False, useChirality=True, maxMatches=33)
    if not matches or len(matches)>32:
        return None
    proposals = set()
    for match in matches:
        changes = set()
        for i, j in zip(order, match):
            a, b = mol.GetAtomWithIdx(i), target.GetAtomWithIdx(j)
            if (a.GetFormalCharge()!=b.GetFormalCharge() or a.GetIsotope()!=b.GetIsotope()
                    or a.IsInRing()!=b.IsInRing() or a.GetIsAromatic()!=b.GetIsAromatic()):
                break
            if a.GetAtomicNum()!=b.GetAtomicNum():
                if i not in possible:
                    break
                try:
                    if domain(a)!=domain(b):
                        break
                except ValueError:
                    break
                changes.add(("X", i))
            elif b.GetDegree()>a.GetDegree():
                if (i in lock or a.GetAtomicNum()!=6 or a.GetTotalNumHs()<1 or a.GetChiralTag()
                        or a.GetIsotope() or a.GetFormalCharge() or b.GetDegree()!=a.GetDegree()+1
                        or not any(n.GetIdx() not in match and
                                   target.GetBondBetweenAtoms(j,n.GetIdx()).GetBondType()==Chem.BondType.SINGLE
                                   for n in b.GetNeighbors())):
                    break
                changes.add(("R", i))
        else:
            proposals.add(frozenset(changes))
    if not proposals:
        return None
    # Equally good but differently located changes are not evidence for a unique cut.
    size = min(map(len, proposals))
    best = [p for p in proposals if len(p)==size]
    return best[0] if len(best)==1 and 0<size<=5 else None


def observations(mol, keep, rows, missed, lock, flexible, deadline):
    query, order, possible = _query(mol, keep, lock-flexible)
    counts = Counter()
    seen = set()
    for row in rows:
        if row["problems"] or row["id"] not in missed or row["key"] in seen:
            continue
        if len(seen)>=512 or monotonic()>=deadline:
            return counts, True
        seen.add(row["key"])
        changes = _observations(mol, molecule(row["key"]), query, order, possible, lock)
        if changes:
            counts[changes] += 1
    return counts, False


def extend(mol, keep, moves):
    """Recreate cuts on the source graph and prove its identity before adding any variable."""
    if len({i for _,i in moves})!=len(moves) or not {i for _,i in moves} <= keep:
        raise ValueError("局部改动重叠或切口位置已变化，请单独核对。")
    original = Chem.Mol(mol)
    for atom in original.GetAtoms():
        atom.SetIntProp("_representative", atom.GetIdx())
    edges = cut_edges(original, keep)
    if edges:
        expected = selection_candidate(original, keep, None)["core"]
        fixed, _ = split_selection(original, keep, edges, list(range(1, len(edges)+1)))
        if validated_formula_smiles(fixed)!=expected:
            raise ValueError("切口未能保持原图的方向。")
    else:
        fixed = original
    remap = {a.GetIntProp("_representative"):a.GetIdx() for a in fixed.GetAtoms() if a.HasProp("_representative")}
    if set(remap)!=keep:
        raise ValueError("无法追溯原图选区。")
    edited = Chem.RWMol(fixed)
    choices = {}
    port = len(edges)
    for kind,i in sorted(moves):
        atom = edited.GetAtomWithIdx(remap[i])
        if kind=="X":
            choices[f"X{len(choices)+1}"] = domain(mol.GetAtomWithIdx(i))
            atom.SetAtomMapNum(len(choices))
        else:
            if (kind!="R" or atom.GetAtomicNum()!=6 or atom.GetChiralTag() or atom.GetTotalNumHs()<1
                    or atom.GetNumExplicitHs() or atom.GetNoImplicit()):
                raise ValueError("该位点不能安全替换一个隐式氢。")
            port += 1
            dummy = Chem.Atom(0)
            dummy.SetAtomMapNum(port)
            edited.AddBond(remap[i], edited.AddAtom(dummy), Chem.BondType.SINGLE)
    if port>32 or len(choices)>12:
        raise ValueError("变量过多，请缩小改动范围。")
    Chem.SanitizeMol(edited)
    return dict(core=validated_formula_smiles(edited,len(choices)), x_sites=len(choices), atom_choices=choices or None)


def continue_series(mol, body, rows, paths, proposals, rejected, add, deadline):
    """Grow the two strongest R boundaries. Each accepted step keeps the preceding matches."""
    whole = set(range(mol.GetNumAtoms()))
    limited = False
    with_errors = (ValueError, RuntimeError, Stage1Conflict)
    seeds = [path for path in paths if path[0].get("seed") and not path[0]["lost_baseline"]]
    seeds.sort(key=lambda path: (-len(path[1]),-path[0]["fixed"]))
    for seed, _, pending in seeds[:2]:
        if any(len(p["matched"])==len(rows) for p in proposals):
            break
        if monotonic() >= deadline:
            limited = True
            break
        missed = {k for k,v in pending.items() if v["code"]=="template_mismatch"}-set(seed["held"])
        if not missed:
            continue
        keep = set(seed["seed"])
        parent, moves = seed, frozenset()
        try:
            counts, capped = observations(mol,keep,rows,missed,set(body.lock)|set(body.omit),
                                          set(body.flexible)-set(body.omit),deadline)
            limited |= capped or len(counts)>6
        except with_errors:
            rejected.append(dict(reason="核对剩余结构",conflict="无法可靠定位变化，请保留原选区。"))
            continue
        for delta, support in counts.most_common(6):
            if monotonic() >= deadline:
                limited = True
                break
            if delta <= moves:
                continue
            union = moves | delta
            positions = {i for k,i in union if k=="X"}
            detail = "、".join(f"位置 {i+1} "+("设 X" if k=="X" else "将氢设为可选取代位")
                              for k,i in sorted(delta-moves))
            reason = f"{support} 种未匹配结构提示{detail}"
            try:
                group = extend(mol,keep,union)
                step = add(group,"refine",reason,whole-keep | {i for _,i in union},positions,
                           parent,keep,moves=union)
                if step:
                    parent, moves = step, union
                if len(parent["matched"])==len(rows):
                    break
            except with_errors as exc:
                rejected.append(dict(reason=reason,conflict=str(exc) if not isinstance(exc, RuntimeError)
                                     else "未能保持原来的连接与立体信息。"))
    return limited
