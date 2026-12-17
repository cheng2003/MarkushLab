"""Read-only representative design. Coordinates and atom IDs share one immutable input."""
from base64 import b64encode

from typing import Annotated, Literal

from fastapi import Depends, HTTPException
from pydantic import Field
from rdkit import Chem, DataStructs, rdBase
from rdkit.Chem import rdDepictor, rdFingerprintGenerator, rdFMCS
from rdkit.Chem.Draw import rdMolDraw2D
from rdkit.Chem.Scaffolds import MurckoScaffold

from .contracts import Strict
from .storage import decode, encode, fingerprint

Line = Annotated[int, Field(strict=True, ge=1)]
Atom = Annotated[int, Field(strict=True, ge=0, lt=1000)]
COLORS = {"common": (.64, .89, .76), "element": (.53, .76, 1.),
          "chain": (1., .77, .47), "branch": (.85, .71, 1.), "unknown": (1., .64, .64)}


class Selection(Strict):
    lines: list[Line] = Field(min_length=1, max_length=10)
    alternatives: dict[str, Annotated[int, Field(strict=True, ge=0, lt=64)]] = Field(default_factory=dict, max_length=10)
    expected_head: str | None


class Experiment(Selection):
    basis: str = Field(min_length=64, max_length=64)
    lock: list[Atom] = Field(default_factory=list, max_length=1000)
    bridge: list[Atom] = Field(default_factory=list, max_length=20)
    flexible: list[Atom] = Field(default_factory=list, max_length=12)
    selected: list[Atom] = Field(default_factory=list, max_length=1000)
    operation: Literal["suggest", "keep", "link", "length", "ring", "atom", "cut"] = "suggest"
    use_model: bool = Field(False, strict=True)
    rounds: int = Field(1, ge=1, le=3, strict=True)


def valid_rows(rows):
    return [r for r in rows if r.get("key") and not r["problems"]]


def recommend(rows, count):
    unique = {}
    for row in valid_rows(rows):
        unique.setdefault(row["key"], row)
    items = list(unique.values())
    if not items:
        return []
    gen = rdFingerprintGenerator.GetMorganGenerator(radius=2, fpSize=2048, includeChirality=True)
    mols = [Chem.MolFromSmiles(r["key"]) for r in items]
    fps = [gen.GetFingerprint(m) for m in mols]
    shapes = [MurckoScaffold.MurckoScaffoldSmiles(mol=m) for m in mols]
    # For large imports bound the centre calculation, but consider every row for admission.
    sample = fps[::max(1, (len(fps)+511)//512)]
    central = [sum(DataStructs.BulkTanimotoSimilarity(fp, sample))/len(sample) for fp in fps]
    nearest = [0.] * len(items)
    remaining, taken, result = set(range(len(items))), set(), []
    while remaining and len(result) < count:
        def score(i):
            if not result:
                return central[i], -i
            return .48*(1-nearest[i]) + .36*central[i] + .16*(shapes[i] not in taken), -i

        idx = max(remaining, key=score)
        why = ("接近整批结构中心" if not result else "补充不同的环系或骨架" if shapes[idx] not in taken
               else "补充差异较大的侧链或连接" if nearest[idx] < .6 else "补充同系列取代位置")
        result.append(dict(line=items[idx]["line"], reason=why, centrality=round(central[idx], 3)))
        taken.add(shapes[idx])
        remaining.remove(idx)
        nearby = DataStructs.BulkTanimotoSimilarity(fps[idx], fps)
        nearest = [max(a, b) for a, b in zip(nearby, nearby)]
    return result


def _matches(mols):
    if len(mols) == 1:
        return [[tuple(range(mols[0].GetNumAtoms()))]], ""
    mcs = rdFMCS.FindMCS(mols, timeout=4, ringMatchesRingOnly=True, completeRingsOnly=True,
                         atomCompare=rdFMCS.AtomCompare.CompareAnyHeavyAtom,
                         bondCompare=rdFMCS.BondCompare.CompareOrderExact, matchChiralTag=True)
    if mcs.canceled or mcs.numAtoms < 2:
        return [[()] for _ in mols], ("共同结构搜索超时" if mcs.canceled else "未找到连续的共同结构")
    query = Chem.MolFromSmarts(mcs.smartsString)
    choices = [list(m.GetSubstructMatches(query, uniquify=False, maxMatches=65)) for m in mols]
    if not all(choices):
        return [[()] for _ in mols], "无法复核共同结构"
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
    warning = "对应方式较多，仅列出前 64 种。" if any(len(a) > 64 for a in choices) else ""
    return [[anchor], *[opts[:64] for opts in choices[1:]]], warning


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
    choices, message = _matches(mols)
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
            if n and mapping:
                try:
                    rdDepictor.GenerateDepictionMatching2DStructure(mol, mols[0], list(zip(maps[0], mapping)))
                except (ValueError, RuntimeError):
                    message = "部分结构无法统一方向，请按原子对应核对。"
                    rdDepictor.Compute2DCoords(mol)
            else:
                rdDepictor.Compute2DCoords(mol)
            view.update(_picture(mol, mapping, maps[0], palette))
    return dict(basis=basis, views=views, common=list(maps[0]), message=message,
                differences=differences), mols, maps


def install_compare(api, store, current, access, scoped):
    from .workspace_proposals import experiment, can_advise
    base = "/api/projects/{project}/batches/{batch}/representatives"

    def source(project, batch, user, body=None):
        with store.connection() as db:
            db.execute("BEGIN")
            state = access(db, project, user)
            if state["batch_id"] != batch or (body and body.expected_head != state["head_id"]):
                raise HTTPException(409, "批次或当前版本已更新，请重新对齐。")
            return decode(scoped(db, "batches", project, batch)["records"])

    @api.get(base)
    def representatives(project: str, batch: str, count: int = 6, user=Depends(current)):
        if not 1 <= count <= 10:
            raise ValueError("推荐数量为 1 到 10。")
        rows = source(project, batch, user)
        return {"points": recommend(rows, count), "agent": can_advise()}

    @api.post(base+"/align")
    def compare(project: str, batch: str, body: Selection, user=Depends(current)):
        rows = source(project, batch, user, body)
        with rdBase.BlockLogs():
            return align(rows, body)[0]

    @api.post(base+"/try")
    def preview(project: str, batch: str, body: Experiment, user=Depends(current)):
        rows = source(project, batch, user, body)
        with rdBase.BlockLogs():
            view, mols, maps = align(rows, body, False)
            if body.basis != view["basis"]:
                raise HTTPException(409, "选区依据已改变，请重新对齐后再试算。")
            return experiment(rows, body, view, mols, maps, lambda: bool(source(project, batch, user, body)))
