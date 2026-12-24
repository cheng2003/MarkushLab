"""Read-only representative design. Coordinates and atom IDs share one immutable input."""
from base64 import b64encode
from functools import lru_cache

from typing import Annotated, Literal

from fastapi import Depends, HTTPException
from pydantic import Field
from rdkit import Chem, DataStructs, rdBase
from rdkit.Chem import rdDepictor, rdFingerprintGenerator, rdFMCS
from rdkit.Chem.Draw import rdMolDraw2D
from rdkit.Chem.Scaffolds import MurckoScaffold

from markush.contracts import Strict
from markush.chemistry import ring_atom_systems
from markush.storage import decode, encode, fingerprint
from markush.formulas.designs.boundaries import boundaries

Line = Annotated[int, Field(strict=True, ge=1)]
Atom = Annotated[int, Field(strict=True, ge=0, lt=1000)]
COLORS = {"common": (.64, .89, .76), "element": (.53, .76, 1.),
          "chain": (1., .77, .47), "branch": (.85, .71, 1.), "unknown": (1., .64, .64)}


class Selection(Strict):
    # Preserve the published OpenAPI component name after the module move.
    __module__ = "markush.workspace_compare"
    lines: list[Line] = Field(min_length=1, max_length=10)
    alternatives: dict[str, Annotated[int, Field(strict=True, ge=0, lt=64)]] = Field(default_factory=dict, max_length=10)
    expected_head: str | None


class Experiment(Selection):
    basis: str = Field(min_length=64, max_length=64)
    lock: list[Atom] = Field(default_factory=list, max_length=1000)
    bridge: list[Atom] = Field(default_factory=list, max_length=20)
    flexible: list[Atom] = Field(default_factory=list, max_length=12)
    selected: list[Atom] = Field(default_factory=list, max_length=1000)
    operation: Literal["suggest", "keep", "link", "length", "ring", "atom", "cut", "extend"] = "suggest"
    omit: list[Atom] = Field(default_factory=list, max_length=1000)
    use_model: bool = Field(False, strict=True)
    rounds: int = Field(1, ge=1, le=3, strict=True)


def valid_rows(rows):
    return [r for r in rows if r.get("key") and not r["problems"]]


def recommend(rows, count):
    from collections import Counter
    from rdkit.Chem import rdMolDescriptors
    unique = {}
    valid = valid_rows(rows)
    for row in valid:
        unique.setdefault(row["key"], row)
    items = list(unique.values())
    if not items:
        return []
    gen = rdFingerprintGenerator.GetMorganGenerator(radius=2, fpSize=2048, includeChirality=True)
    mols = [Chem.MolFromSmiles(r["key"]) for r in items]
    fps = [gen.GetFingerprint(m) for m in mols]
    shapes = [MurckoScaffold.MurckoScaffoldSmiles(mol=m) for m in mols]
    frequency = Counter(shapes)
    copies = Counter(r["key"] for r in valid)
    def features(mol):
        tags = set()
        if rdMolDescriptors.CalcNumBridgeheadAtoms(mol):
            tags.add("桥头连接")
        if rdMolDescriptors.CalcNumSpiroAtoms(mol):
            tags.add("螺环连接")
        if any(len(r)>=12 for r in mol.GetRingInfo().AtomRings()):
            tags.add("大环")
        if any(a.GetAtomicNum()==16 and a.GetDegree()==1 and
               a.GetBonds()[0].GetBondType()==Chem.BondType.DOUBLE for a in mol.GetAtoms()):
            tags.add("末端双键硫")
        return tags
    tags, covered = [features(m) for m in mols], set()
    # For large imports bound the centre calculation, but consider every row for admission.
    sample = fps[::max(1, (len(fps)+511)//512)]
    central = [sum(DataStructs.BulkTanimotoSimilarity(fp, sample))/len(sample) for fp in fps]
    nearest = [0.] * len(items)
    remaining, taken, result = set(range(len(items))), set(), []
    while remaining and len(result) < count:
        def score(i):
            if not result:
                return central[i], -i
            new_series = shapes[i] not in taken
            support = frequency[shapes[i]] / len(items)
            return (.44*(1-nearest[i]) + .36*central[i] + .16*new_series + .16*support*new_series
                    + .15*bool(tags[i]-covered)), -i

        idx = max(remaining, key=score)
        extra = sorted(tags[idx]-covered)
        why = ("接近整批结构中心" if not result else "补充"+extra[0] if extra else
               "补充不同的环系或骨架" if shapes[idx] not in taken else "补充同系列差异")
        result.append(dict(line=items[idx]["line"], reason=why, centrality=round(central[idx], 3),
                           same_scaffold=frequency[shapes[idx]] if shapes[idx] else None,
                           copies=copies[items[idx]["key"]], features=sorted(tags[idx])))
        covered.update(tags[idx])
        taken.add(shapes[idx])
        remaining.remove(idx)
        nearby = DataStructs.BulkTanimotoSimilarity(fps[idx], fps)
        nearest = [max(a, b) for a, b in zip(nearest, nearby)]
    return result


def _projections(mols, query):
    if query is None or query.GetNumAtoms() < 2 or len(Chem.GetMolFrags(query)) != 1:
        return None
    choices = [list(m.GetSubstructMatches(query, uniquify=False, useChirality=True, maxMatches=65))
               for m in mols]
    return choices if all(choices) else None


def _common_ring(mols, minimum):
    """A complete connected ring system is a lower bound, never proof of a maximum."""
    seed = min(mols, key=lambda m: m.GetNumHeavyAtoms())
    for atoms in sorted(ring_atom_systems(seed), key=lambda s: (-len(s), sorted(s))):
        if len(atoms) <= minimum:
            break
        query = Chem.MolFromSmarts(Chem.MolFragmentToSmarts(seed, sorted(atoms), isomericSmarts=True))
        if choices := _projections(mols, query):
            return choices


@lru_cache(maxsize=32)
def _matches(keys):
    """Identical ordered inputs must give the same atom map at preview and at trial."""
    mols = [Chem.MolFromSmiles(key) for key in keys]
    if len(mols) == 1:
        return ((tuple(range(mols[0].GetNumAtoms())),),), "", False
    params = rdFMCS.MCSParameters()
    params.Timeout = 4
    params.AtomTyper = rdFMCS.AtomCompare.CompareAnyHeavyAtom
    params.BondTyper = rdFMCS.BondCompare.CompareOrderExact
    params.AtomCompareParameters.MatchChiralTag = True
    params.BondCompareParameters.MatchStereo = True
    params.BondCompareParameters.CompleteRingsOnly = True
    params.BondCompareParameters.RingMatchesRingOnly = True
    params.AtomCompareParameters.RingMatchesRingOnly = True
    mcs = rdFMCS.FindMCS(mols, params)
    choices = _projections(mols, mcs.queryMol)
    partial = mcs.canceled or not choices
    if partial:
        choices = _common_ring(mols, len(choices[0][0]) if choices else 0) or choices
        # A very broad element search can spend its whole budget on the
        # wrong orientation. An exact-element pass is independent evidence
        # for a larger lower bound, never a claim of optimality.
        if not choices or len(choices[0][0])*3 < min(m.GetNumHeavyAtoms() for m in mols):
            params.Timeout = 1
            params.AtomTyper = rdFMCS.AtomCompare.CompareElements
            exact = rdFMCS.FindMCS(mols, params)
            fallback = _projections(mols, exact.queryMol)
            if fallback and (not choices or len(fallback[0][0]) > len(choices[0][0])):
                choices = fallback
    warning = "共同结构搜索超时。" if mcs.canceled else ""
    if not choices:
        return tuple(((),) for _ in keys), warning+"未能复核连续的共同结构。", True
    if partial:
        warning += f"已在每个代表分子上核对 {len(choices[0][0])} 个原子的局部对应，最大共同结构未确定。"
    anchor = choices[0][0]
    reference = [mols[0].GetAtomWithIdx(i) for i in anchor]

    def rank(match):
        cost = 0
        for left, idx in zip(reference, match):
            right = mol.GetAtomWithIdx(idx)
            cost += 4*(left.GetAtomicNum() != right.GetAtomicNum()) + 2*abs(left.GetDegree()-right.GetDegree())
            cost += 3*(left.GetIsAromatic() != right.GetIsAromatic())
        return cost, match

    for mol, options in zip(mols[1:], choices[1:]):
        options.sort(key=rank)
    if any(len(a) > 64 for a in choices):
        warning += "对应方式较多，仅列出前 64 种。"
    return ((anchor,), *(tuple(opts[:64]) for opts in choices[1:])), warning, partial


def _neighbors(mols, lines):
    """Suggest a closer comparison around the same reference, without dropping inputs."""
    gen = rdFingerprintGenerator.GetMorganGenerator(radius=2, fpSize=2048, includeChirality=True)
    scores = DataStructs.BulkTanimotoSimilarity(gen.GetFingerprint(mols[0]),
                                               [gen.GetFingerprint(m) for m in mols[1:]])
    order = sorted(zip(scores, lines[1:]), key=lambda pair: (-pair[0],pair[1]))
    if len(order)<2 or order[0][0] <= order[-1][0]:
        return []
    split = max(range(1,len(order)), key=lambda i: order[i-1][0]-order[i][0])
    return [lines[0], *(line for _,line in order[:split])]


def _classify(mols, maps):
    if not maps[0]:
        return [{} for _ in mols], {}
    painted = [{} for _ in mols]
    differences = {}
    for column, ref in enumerate(maps[0]):
        atoms = [mol.GetAtomWithIdx(mapping[column]) for mol, mapping in zip(mols, maps)]
        signatures = {(a.GetAtomicNum(), a.GetIsAromatic(), a.GetFormalCharge(), a.GetIsotope()) for a in atoms}
        outside = []
        for atom, mapping in zip(atoms, maps):
            outside.append(tuple(sorted((n.GetSymbol(), n.IsInRing()) for n in atom.GetNeighbors()
                                        if n.GetIdx() not in mapping)))
        changed = len(set(outside)) > 1
        kind = ("element" if len(signatures) > 1 else
                ("branch" if atoms[0].IsInRing() else "chain") if changed else "common")
        if kind != "common":
            differences[ref] = kind
        for atom, palette in zip(atoms, painted):
            palette[atom.GetIdx()] = kind
    for mol, palette in zip(mols, painted):
        for atom in mol.GetAtoms():
            if atom.GetIdx() not in palette:
                palette[atom.GetIdx()] = "chain" if not atom.IsInRing() and atom.GetDegree() == 2 else "branch"
    return painted, differences


def _picture(mol, mapping, anchor, palette):
    drawer = rdMolDraw2D.MolDraw2DCairo(600, 340)
    options = drawer.drawOptions()
    options.fixedBondLength = 39
    options.padding = .10
    options.fillHighlights = True
    options.highlightRadius = .34
    color = {i: COLORS[palette.get(i, "unknown")] for i in range(mol.GetNumAtoms())}
    bonds = {b.GetIdx(): color[b.GetBeginAtomIdx()] for b in mol.GetBonds()
             if color[b.GetBeginAtomIdx()] == color[b.GetEndAtomIdx()]}
    drawer.DrawMolecule(mol, highlightAtoms=list(color), highlightBonds=list(bonds),
                        highlightAtomColors=color, highlightBondColors=bonds)
    drawer.FinishDrawing()
    refs = dict(zip(mapping, anchor))
    atoms = []
    for atom in mol.GetAtoms():
        i = atom.GetIdx()
        pos = drawer.GetDrawCoords(i)
        atoms.append(dict(i=i, ref=refs.get(i), symbol=atom.GetSymbol(), h=atom.GetTotalNumHs(),
                          kind=palette.get(i, "unknown"), x=round(pos.x, 2), y=round(pos.y, 2)))
    return dict(atoms=atoms, image=b64encode(drawer.GetDrawingText()).decode("ascii"),
                rings=[list(r) for r in mol.GetRingInfo().AtomRings()],
                bonds=[dict(i=b.GetIdx(), a=b.GetBeginAtomIdx(), b=b.GetEndAtomIdx(), ring=b.IsInRing(),
                            single=b.GetBondType() == Chem.BondType.SINGLE) for b in mol.GetBonds()])


def _description(mols, maps, n):
    if n == 0:
        return ["基准图，以下位置按本图编号"]
    if not maps[0]:
        return ["对应未定，请换基准或单图核对"]
    notes = []
    for i,j in zip(maps[0], maps[n]):
        a,b = mols[0].GetAtomWithIdx(i), mols[n].GetAtomWithIdx(j)
        if a.GetAtomicNum()!=b.GetAtomicNum():
            notes.append(f"{'环内' if a.IsInRing() else ''}位置 {i+1} · {a.GetSymbol()} → {b.GetSymbol()}")
        if a.GetDegree()!=b.GetDegree():
            notes.append(f"位置 {i+1} · 连接数 {a.GetDegree()} → {b.GetDegree()}")
    if mols[n].GetNumHeavyAtoms()!=mols[0].GetNumHeavyAtoms():
        notes.append(f"重原子数相差 {mols[n].GetNumHeavyAtoms()-mols[0].GetNumHeavyAtoms():+d}")
    if not notes:
        notes.append("与基准结构相同" if Chem.MolToSmiles(mols[0])==Chem.MolToSmiles(mols[n])
                     else "当前对应不足以定位全部差异，请核对外围或立体信息")
    return notes


def align(rows, body, pictures=True):
    table = {r["line"]: r for r in valid_rows(rows)}
    if len(set(body.lines)) != len(body.lines) or not set(body.lines) <= table.keys():
        raise ValueError("请选择不同的有效输入行。")
    selected = [table[i] for i in body.lines]
    if not set(body.alternatives) <= {str(i) for i in body.lines[1:]}:
        raise ValueError("请重新选择待比较的编号。")
    mols = [Chem.MolFromSmiles(r["key"]) for r in selected]
    if any(not mol or mol.GetNumAtoms() >= 1000 for mol in mols):
        raise ValueError("结构过大或无法解析，请单独打开结构画布。")
    choices, message, partial = _matches(tuple(r["key"] for r in selected))
    maps, views = [], []
    for row, options in zip(selected, choices):
        index = body.alternatives.get(str(row["line"]), 0)
        if index >= len(options):
            raise ValueError("对应方式已变化，请重新对齐。")
        maps.append(options[index])
        views.append(dict(id=row["id"], line=row["line"], option=index, options=len(options)))
    painted, differences = _classify(mols, maps)
    basis = fingerprint(encode([body.expected_head, [[r["line"], r["key"]] for r in selected], maps]))
    if pictures:
        for n, (mol, mapping, view, palette) in enumerate(zip(mols, maps, views, painted)):
            view["description"] = _description(mols, maps, n)
            if n and mapping:
                try:
                    rdDepictor.GenerateDepictionMatching2DStructure(mol, mols[0], list(zip(maps[0], mapping)))
                except (ValueError, RuntimeError):
                    message += "部分结构无法统一方向，请按原子对应核对。"
                    rdDepictor.Compute2DCoords(mol)
            else:
                rdDepictor.Compute2DCoords(mol)
            view.update(_picture(mol, mapping, maps[0], palette))
    weak = len(maps[0])*3 < min(m.GetNumHeavyAtoms() for m in mols)
    if weak and maps[0]:
        message += "共同部分不足最小分子重原子的三分之一，建议按相近系列比较。"
    result = dict(basis=basis, views=views, common=list(maps[0]), message=message, differences=differences,
                  partial=partial, nearby=_neighbors(mols, body.lines) if weak or partial else [])
    if pictures and maps[0]:
        result["boundary"] = boundaries(mols[0], maps[0])
    return result, mols, maps


def install_compare(api, store, current, access, scoped):
    from markush.workspace_advice import can_advise
    from markush.formulas.designs.proposals import experiment
    base = "/api/projects/{project}/batches/{batch}/representatives"

    def source(project, batch, user, body=None, *, constraints=None):
        with store.connection() as db:
            db.execute("BEGIN")
            state = access(db, project, user)
            if state["batch_id"] != batch or (body and body.expected_head != state["head_id"]):
                raise HTTPException(409, "批次或当前版本已更新，请重新对齐。")
            if constraints is not None and body.expected_head:
                from markush.substituents.drawing import catalog as stage1_drawing
                from markush.revisions import structure_locks
                from markush.revisions.changes import Stage1Conflict
                from markush.revisions.decisions import decisions_for
                revision = scoped(db, "revisions", project, body.expected_head)
                if revision["batch_id"]!=batch:
                    raise HTTPException(409, "当前稿与输入批次不一致，请重新对齐。")
                history = stage1_drawing.history_for(db, body.expected_head)
                decisions = decisions_for(db, body.expected_head)
                constraints.update(protected=[d["id"] for d in decisions], history=history,
                                   locks=structure_locks.for_revision(db,body.expected_head))
                # Comparing the original inputs remains available even when the draft cannot be regrouped.
                if revision["stage"]!=1:
                    constraints["read_only"] = "当前稿已进入后续阶段，只能对照原始输入。"
                else:
                    rules = decode(revision["data"])
                    if revision["reviewed_at"]:
                        constraints["read_only"] = "当前稿已审核。如需采用，请先建立修订稿。"
                    try:
                        constraints.update(stage1_drawing.drawing_context(rules, decisions, history), previous=rules)
                    except Stage1Conflict as exc:
                        constraints["read_only"] = str(exc)
            return decode(scoped(db, "batches", project, batch)["records"])

    @api.get(base)
    def representatives(project: str, batch: str, count: int = 6, user=Depends(current)):
        if not 1 <= count <= 10:
            raise ValueError("推荐数量为 1 到 10。")
        rows = source(project, batch, user)
        return {"points": recommend(rows, count), "agent": can_advise("representatives")}

    @api.post(base+"/align")
    def compare(project: str, batch: str, body: Selection, user=Depends(current)):
        rows = source(project, batch, user, body)
        with rdBase.BlockLogs():
            return align(rows, body)[0]

    @api.post(base+"/try")
    def preview(project: str, batch: str, body: Experiment, user=Depends(current)):
        constraints = {}
        rows = source(project, batch, user, body, constraints=constraints)
        with rdBase.BlockLogs():
            view, mols, maps = align(rows, body, False)
            if body.basis != view["basis"]:
                raise HTTPException(409, "选区依据已改变，请重新对齐后再试算。")
            result = experiment(rows, body, view, mols, maps, lambda: bool(source(project, batch, user, body)),
                                constraints=constraints)
            source(project, batch, user, body)
            return result
