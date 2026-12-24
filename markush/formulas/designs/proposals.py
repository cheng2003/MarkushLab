"""Compile bounded graph actions, check every input and optionally rank those actions."""
import json
from time import monotonic

from rdkit import Chem

from markush.substituents.drawing import catalog as stage1_drawing
from markush.revisions import structure_locks
from markush.agents.providers import workbuddy_sdk
from markush.chemistry import atom_variable_positions, core_site_labels, molecule, validated_formula_smiles
from .boundaries import boundaries
from markush.substituents.fragments.quality import fragment_profile
from .series import domain as _domain, continue_series
from markush.formulas.selection import selection_candidate, split_selection
from markush.substituents.matching.candidates import solve_rows, suggest_missing_site
from markush.revisions.changes import Stage1Conflict
from markush.workspace_advice import can_advise, request_advice
from markush.storage import encode, fingerprint


def rank_proposals(options, before_send):
    """Send neither molecule strings nor sample IDs. Never interpret free model text as graph edits."""
    if not can_advise("representatives"):
        return {"warning": "外部模型未启用。已保留本机试算。"}
    # The aliases exist for this request only. Resolve them against the
    # immutable trial results, never against a browser-supplied edit.
    eligible = [o for o in options if o["matched"] and not o["lost"] and not o.get("lost_baseline")]
    if not eligible:
        return {"warning": "没有保留基准及上一步全部已还原编号的候选，已保留原图。"}
    catalog = {f"A{i}": option for i, option in enumerate(eligible, 1)}
    facts = [dict(action=alias, operation=o["operation"], atoms=o["atoms"], unique=len(o["matched"]),
                  uncertain=len(o["ambiguous"]), gained=len(o["gained"]), lost=len(o["lost"]),
                  fixed=o["fixed"], sites=len(o["labels"]), cut_bonds=o.get("boundary", []),
                  x_atoms=o.get("x_atoms", []), remaining=len(o.get("unresolved", [])),
                  next=o.get("next_moves", [])) for alias, o in catalog.items()]
    prompt = ("你是化学通式设计助手。从已通过选区约束的候选中选一个优先核对的操作。兼顾原骨架、"
              "覆盖、歧义和变量复杂度。unique 是唯一还原数，uncertain 是待确认数，gained 和 lost 相对于各自上一步。"
              "fixed 是固定重原子数，sites 为变量数。cut_bonds 为切口的原子编号对，x_atoms 为允许变化的原子编号。"
              "若有未覆盖编号，可以从所选候选的 next 再提议一个动作。X 指对齐后有元素差异的位置，R 指保留侧到末端的键。"
              "不得给出未列的动作。候选数据 " + encode(facts) +
              '。严格只返回一个 JSON 对象，格式为 {"action":"候选编号","reason":"中文简述"}。'
              '如需继续试算，可增加一个键 "next"，值必须为所选方案 next 列表中一个动作的 id。'
              "action 的值必须从候选编号中原样选取。"
              "reason 的内容用 100 字以内的中文说明，避免字段名，不推测未知结构或给出法律结论。")
    if len(prompt) > 20000:
        return {"warning": "试算候选信息过多，请缩小选区。未发送模型请求。"}

    def validate(payload):
        if (isinstance(payload, dict) and set(payload) in ({"action", "reason"}, {"action", "reason", "next"})
                and isinstance(payload["action"], str) and payload["action"] in catalog
                and ("next" not in payload or any(m["id"] == payload["next"] for m in
                                                   catalog[payload["action"]].get("next_moves", [])))
                and isinstance(payload["reason"], str) and 0 < len(payload["reason"].strip()) <= 400):
            return {"action": catalog[payload["action"]]["id"], "reason": payload["reason"].strip(),
                    "model": workbuddy_sdk.MODEL, "next": payload.get("next")}

    return request_advice(
        prompt, before_send, validate,
        correction=" 上次结果无法核验。仅输出上述 JSON 对象，合法编号为 " + "、".join(catalog) + "。",
        unavailable="未能完成模型调用。整批试算已保留，可以稍后重试。",
        invalid="两次回复的格式或候选编号均未通过核对。已保留整批试算，请自行选择。",
        stale="试算依据已变，请刷新后重新比较。",
    )


def _mark(mol, locations):
    result, choices = Chem.Mol(mol), {}
    if len(locations) > 12:
        raise ValueError("单次最多设置 12 个 X 位。")
    for idx, i in enumerate(sorted(locations), 1):
        atom = result.GetAtomWithIdx(i)
        choices[f"X{idx}"] = _domain(atom)
        atom.SetAtomMapNum(idx)
    return result, choices


def _bridge_pin(original, body, group, removed):
    """Contract only a user-approved simple ring path. Pin the resulting two-ended site and both anchors."""
    if not removed or removed != set(body.bridge) or not removed <= set(body.lock):
        raise ValueError("仅可变更明确指定的环内连接段。")
    ends = [n.GetIdx() for i in removed for n in original.GetAtomWithIdx(i).GetNeighbors()
            if n.GetIdx() not in removed]
    if (len(ends) != 2 or len(set(ends)) != 2 or not set(ends) <= set(body.lock)
            or any(not original.GetAtomWithIdx(i).IsInRing() or original.GetAtomWithIdx(i).GetDegree()!=2
                   or original.GetAtomWithIdx(i).GetIsAromatic() or original.GetAtomWithIdx(i).GetChiralTag()
                   for i in removed) or any(original.GetAtomWithIdx(i).GetChiralTag() for i in ends)
            or not any(removed | set(ends) <= set(r) for r in original.GetRingInfo().AtomRings())):
        raise ValueError("请选择同一环内连续、无支化的连接段，并锁定两侧不同的连接原子。")
    target = molecule(group["core"])
    sites = [a for a in target.GetAtoms() if not a.GetAtomicNum()]
    if len(sites)!=1 or not sites[0].IsInRing() or sites[0].GetDegree()!=2:
        raise ValueError("环内变量须保留原来的两个连接端。")
    ref = Chem.RWMol(original)
    for idx in sorted(removed,reverse=True):
        ref.RemoveAtom(idx)
    remap = lambda i: i-sum(k<i for k in removed)
    center = ref.AddAtom(Chem.Atom(sites[0]))
    for i in ends:
        ref.AddBond(remap(i),center,Chem.BondType.SINGLE)
    Chem.SanitizeMol(ref)
    if Chem.MolToSmiles(ref)!=Chem.MolToSmiles(target):
        raise ValueError("环的连接顺序已变化，请重新选取。")
    indices = [remap(i) for i in body.lock if i not in removed]+[center]
    match = target.GetSubstructMatch(ref, useChirality=True)
    if not match:
        raise ValueError("无法追溯环内连接方向。")
    return [structure_locks.validate(dict(group, atoms=[match[i] for i in indices]), group)]


def _pin(original, body, positions, group):
    if not body.lock:
        return []
    changing = set(body.lock) & positions
    if changing - set(body.flexible):
        raise ValueError("X 位与完全锁定的原子冲突。原锁定已保留，可单独指定允许变化的位置。")
    # Project the approved X domains onto the *original* graph before testing
    # the induced subgraph. Off-lock atoms must not acquire silent exceptions.
    projected, choices = _mark(original, positions)
    smiles = Chem.MolToSmiles(projected, canonical=False)
    order = json.loads(projected.GetProp("_smilesAtomOutputOrder"))
    reference = dict(core=smiles, atoms=[order.index(i) for i in body.lock],
                     x_sites=len(choices), atom_choices=choices or None)
    return [structure_locks.validate(reference, group)]


def _cut(mol, a, b):
    bond = mol.GetBondBetweenAtoms(a, b)
    if not bond or bond.IsInRing() or bond.GetBondType() != Chem.BondType.SINGLE:
        raise ValueError("请点选非环单键。切分成环片段时请使用完整环系选区。")
    temp = Chem.RWMol(mol)
    temp.RemoveBond(a, b)
    return next(set(part) for part in Chem.GetMolFrags(temp) if a in part)


def chain_segments(mol):
    chain = {atom.GetIdx() for atom in mol.GetAtoms()
             if atom.GetAtomicNum() == 6 and atom.GetTotalNumHs() == 2 and atom.GetDegree() == 2
             and not atom.IsInRing() and not atom.GetIsAromatic()}
    while chain:
        group, queue = set(), [chain.pop()]
        while queue:
            i = queue.pop()
            group.add(i)
            for atom in mol.GetAtomWithIdx(i).GetNeighbors():
                if atom.GetIdx() in chain:
                    queue.append(atom.GetIdx())
                    chain.remove(atom.GetIdx())
        if len(group) <= 20:
            yield group


def _second_pass(mol, lock, rows, parents):
    """Extend an observed linker while leaving its two flanking atoms intact.

    A variable terminal branch can mask a valid linker for an entire series.
    Only compose cuts when both boundaries round-trip on the original graph.
    """
    whole = set(range(mol.GetNumAtoms()))
    all_chains = list(chain_segments(mol))
    through = []
    for chain in all_chains:
        ends = {n.GetIdx() for i in chain for n in mol.GetAtomWithIdx(i).GetNeighbors()
                if n.GetIdx() not in chain}
        if len(ends) == 2 and not chain & lock and all(mol.GetAtomWithIdx(i).GetDegree() > 1 for i in ends):
            through.append((chain, ends))
    if not through:
        return
    longest = max((len(c) for row in rows if row["key"] and not row["problems"]
                   for c in chain_segments(molecule(row["key"]))), default=1)
    for chain, ends in sorted(through, key=lambda p: -len(p[0]))[:2]:
        base = next((p for p in parents if p["operation"] == "link" and
                     p["atoms"] == sorted(i+1 for i in chain)), None)
        if not base:
            continue
        cuts = []
        for bond in mol.GetBonds():
            if bond.IsInRing() or bond.GetBondType() != Chem.BondType.SINGLE:
                continue
            a, b = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
            if a in chain or b in chain:
                continue
            keep = _cut(mol, a, b)
            if not chain <= keep:
                keep = whole-keep
            if not (lock | ends | chain) <= keep:
                continue
            side = whole-keep
            # Preserve ring systems and prioritize a whole terminal chain
            # over a cut through its middle or through a functional group.
            if any(mol.GetAtomWithIdx(i).IsInRing() for i in side):
                continue
            alkyl = all(mol.GetAtomWithIdx(i).GetAtomicNum() == 6 and
                        all(b.GetBondType() == Chem.BondType.SINGLE for b in mol.GetAtomWithIdx(i).GetBonds())
                        for i in side)
            cuts.append(((not alkyl, -len(side) if alkyl else len(side)), bond, keep))
        for _, bond, keep in sorted(cuts, key=lambda item: item[0])[:2]:
            first = selection_candidate(mol, keep, None)
            fixed, _ = split_selection(mol, keep, [bond], [1])
            if validated_formula_smiles(fixed) != first["core"]:
                continue
            # FragmentOnBonds preserves source order. Check the identity
            # before remapping the chain into the remaining component.
            chain_atoms = {n for n, i in enumerate(sorted(keep)) if i in chain}
            if not any(chain_atoms == part for part in chain_segments(fixed)):
                continue
            for label in (f"C0-C{longest}", "L"):
                combined = selection_candidate(fixed, set(range(fixed.GetNumAtoms()))-chain_atoms, label)
                yield combined["core"], label, (whole-keep)|chain, base


def _ring_systems(mol):
    systems = []
    for ring in mol.GetRingInfo().AtomRings():
        merged = set(ring)
        for item in systems[:]:
            if merged & item:
                merged.update(item)
                systems.remove(item)
        systems.append(merged)
    return systems


def _actions(mol, body, view, mols, maps):
    whole = set(range(mol.GetNumAtoms()))
    pick = set(body.selected)
    if body.operation != "suggest":
        if not pick:
            raise ValueError("请先在基准结构上选取原子或键。")
        if body.operation == "cut":
            if len(body.selected) != 2:
                raise ValueError("请先点一条切分键。")
            a, b = body.selected
            for left, right in ((a, b), (b, a)):
                yield "R", _cut(mol, left, right), set(), None, f"切开 {a+1}—{b+1}，保留原子 {left+1} 所在一侧"
        elif body.operation in ("keep", "extend"):
            yield "R", pick, set(), None, "保留选区，在边界设置取代基"
        elif body.operation == "atom":
            yield "X", whole, pick, None, "在点选位置允许原子类型变化"
        else:
            label = {"link": "L", "length": f"C0-C{min(len(pick)+2,20)}", "ring": "环A"}[body.operation]
            yield body.operation, whole-pick, set(), label, f"将选区定义为 {label}，保留两侧连接"
        return
    if body.bridge:
        bridge = set(body.bridge)
        yield "length", whole-bridge, set(), f"C0-C{min(len(bridge)+2,20)}", "保留闭环并试算指定连接段的重复次数"
        yield "link", whole-bridge, set(), "L", "保留闭环并比较指定连接基的两端"
    common = set(view["common"])
    changes = set()
    for idx, kind in view["differences"].items():
        if kind != "element":
            continue
        try:
            domain = _domain(mol.GetAtomWithIdx(idx))
            col = maps[0].index(idx)
            if all(_domain(m.GetAtomWithIdx(mapping[col])) == domain for m, mapping in zip(mols, maps)):
                changes.add(idx)
        except ValueError:
            pass
    # A shortest terminal chain can be wholly inside the MCS. Cut its
    # variable endpoint, never a ring bond. Also retain the untrimmed option.
    ends = {i for i in view["differences"] if mol.GetAtomWithIdx(i).GetDegree() == 1 and i not in changes}
    keep = common - ends
    if changes:
        for idx in sorted(changes)[:3]:
            yield "X", whole, {idx}, None, f"原子 {idx+1} 存在元素差异，先只设一个 X 位"
    if 1 < len(keep) < len(whole):
        yield "R", keep, set(), None, "保留对齐骨架，在外围差异处设置取代基"
        if changes & keep:
            yield "R+X", keep, changes & keep, None, "在相同切口上同时允许对应原子变化"
    if 1 < len(common) < len(whole) and common != keep:
        yield "R", common, set(), None, "保留更长的共同连接段，比较额外保留原子的影响"
    systems = _ring_systems(mol)
    if len(systems) > 1:
        for ring in sorted(systems, key=len)[:2]:
            if not ring & set(body.lock):
                yield "ring", whole-ring, set(), "环A", "将完整环系作为一个片段，保留其他骨架"
    for chain in sorted(chain_segments(mol), key=lambda part: -len(part))[:2]:
        yield "length", whole-chain, set(), f"C0-C{min(len(chain)+2,20)}", "比较连续亚甲基链长，试算含直接连接的范围"
        yield "link", whole-chain, set(), "L", "将同一连接段定义为 L，保留连接方向"
    # Preserve the nearest ring system and cut one external single bond at
    # a time. A lone sample therefore has useful decisions too.
    possible = []
    for bond in mol.GetBonds():
        if bond.IsInRing() or bond.GetBondType() != Chem.BondType.SINGLE:
            continue
        a, b = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        portion = _cut(mol, a, b)
        for side in (portion, whole-portion):
            if len(side) < max(2, len(whole)//2):
                continue
            priority = (not set(body.lock) <= side, len(common-side), -len(side))
            possible.append((priority, side, a, b))
    for _, side, a, b in sorted(possible, key=lambda p: p[0])[:4]:
        yield "R", side, set(), None, f"只切开 {a+1}—{b+1}，比较单个取代位"
        if changes and changes <= side:
            yield "R+X", side, changes, None, f"保留 {a+1}—{b+1} 切口，同时处理元素差异"


def evaluate(group, rows, *, unbound=True, constraints=None, pins=None):
    from markush.substituents.matching.port_search import port_search
    folded = []
    search = None
    if unbound:
        context = constraints or {}
        previous = context.get("previous")
        history = context.get("history", {})
        protected = stage1_drawing._for_drawing(history, stage1_drawing.drawing_key(group))
        protected.update(dict.fromkeys(context.get("protected", ())))
        preferred = (stage1_drawing.matching_assignments(group, previous["groups"], context)
                     if previous else None)
        bound = dict(group, pins=pins) if pins else group
        search = port_search(bound, protected=protected, preferred=preferred)
    auto, pending = solve_rows(group, rows, search=search) if search else solve_rows(group, rows)
    if unbound and pending:
        folded = stage1_drawing.fold_assignments(bound, rows, auto, pending, existing=bool(previous),
                                                 preferred=preferred, protected=protected)
    if search:
        folded = [k for k in auto if k in search.reduced or k in folded]
    ambiguous = [key for key, issue in pending.items() if issue["code"] == "ambiguous_assignment"]
    unresolved = [dict(id=key, code=item["code"], reason=item["reason"]) for key, item in pending.items()
                  if key not in ambiguous]
    # Ambiguity alone is not evidence: require a concrete verified combination.
    verified = [r["id"] for r in rows if not r["problems"] and
                (r["id"] in auto or pending.get(r["id"], {}).get("options"))]
    return dict(matched=list(auto), ambiguous=ambiguous, unresolved=unresolved, fragments=fragment_profile(auto),
                verified=verified, equivalent=folded), auto, pending


def _moves(mol, keep, positions, flexible, changes, differing, lock):
    """Only propose changes supported by aligned differences; retain every existing lock and ring."""
    for i in sorted((changes & keep)-positions-(lock-flexible)):
        yield dict(id=f"X{i+1}", operation="X", atom=i+1), keep, positions | {i}
    for i in sorted((differing & keep)-positions-lock):
        atom = mol.GetAtomWithIdx(i)
        if atom.GetDegree() != 1 or atom.GetBonds()[0].GetBondType() != Chem.BondType.SINGLE:
            continue
        other = atom.GetNeighbors()[0].GetIdx()
        if other in keep and len(keep) > 2:
            yield dict(id=f"R{other+1}-{i+1}", operation="R", bond=[other+1, i+1]), keep-{i}, positions


def experiment(rows, body, view, mols, maps, before_send, *, budget=18, constraints=None):
    use_model = body.use_model and can_advise("representatives")
    mol = mols[0]
    whole = set(range(mol.GetNumAtoms()))
    for indices in (body.lock, body.selected, body.flexible, body.bridge, body.omit):
        if not set(indices) <= whole or len(indices) != len(set(indices)):
            raise ValueError("原子序号与基准图不符，请重新选择。")
    if not set(body.bridge) <= set(body.lock) or set(body.bridge) & set(body.flexible):
        raise ValueError("环内可变链须在锁定范围内，且不能与 X 位重叠。")
    if not set(body.flexible) <= set(body.lock):
        raise ValueError("只允许在锁定选区内指定可变原子。")
    if any(atom.GetAtomMapNum() for atom in mol.GetAtoms()):
        raise ValueError("输入含有原子映射标记，请在画布中核对后再试算。")
    constraints = constraints or {}
    protected = set(constraints.get("protected", []))
    history = constraints.get("history", {})
    locks = constraints.get("locks", [])
    read_only = constraints.get("read_only")
    invalid = [r["line"] for r in rows if r["problems"]]
    rows = [r for r in rows if not r["problems"]]
    anchor = view_key(rows, body.lines[0])
    baseline = {r["id"] for r in rows if not r["problems"] and r["key"] == anchor}
    proposals, rejected, seen, paths = [], [], set(), []
    start = monotonic()

    graph_moves = {}
    candidates = list(_actions(mol, body, view, mols, maps))
    selection = body.selected or view["common"]
    boundary = boundaries(mol, selection, body.lock) if selection else None
    if body.operation=="suggest" and boundary:
        repairs = [("R",set(option["selected"]),set(),None,option["name"]+"，在已核对的边界设置取代位")
                   for option in boundary["options"] if option["removed"] or option["added"] or body.selected]
        candidates = repairs + candidates
    changes = set().union(*(p for _, _, p, _, _ in candidates))

    def add(group, operation, reason, atoms, positions, parent=None, keep=None, *, moves=None):
        allowed_path = operation in ("link","length") and keep and whole-keep==set(body.bridge)
        if keep is not None and body.operation=="suggest" and set(body.selected)-keep and not allowed_path:
            raise ValueError("将移除本次手选的原子。请核对边界建议后再试算。")
        signature = encode(group)
        if signature in seen:
            return
        seen.add(signature)
        removed = (whole-keep) if keep is not None else set()
        pins = (_bridge_pin(mol, body, group, removed) if removed & set(body.lock)
                else _pin(mol, body, positions, group))
        summary, auto, pending = evaluate(
            group, rows, unbound=not read_only, constraints=constraints, pins=pins)
        preserved, _ = stage1_drawing.history_protection(dict(group, assignments=auto), history)
        held = protected | preserved
        if locks and constraints.get("previous") is not None:
            applied = {k:v for k,v in auto.items() if k not in held}
            groups = stage1_drawing._merge(constraints["previous"],group,applied,set(),history)
            if conflict := structure_locks.conflict(locks, groups):
                raise Stage1Conflict(conflict)
        previous = set(parent["matched"]) if parent else baseline
        labels = list(group.get("atom_choices") or {}) + list(core_site_labels(group["core"]).values())
        option = dict(summary, group=group, operation=operation, reason=reason, labels=labels, pins=pins,
                      fixed=molecule(group["core"]).GetNumHeavyAtoms(), atoms=[a+1 for a in sorted(atoms)],
                      id=fingerprint(body.basis+signature)[:16], parent=parent and parent["id"],
                      gained=sorted(auto.keys()-previous), lost=sorted(previous-auto.keys()))
        option["lost_baseline"] = sorted(baseline-auto.keys())
        option["held"] = sorted(held)
        option["ready_ids"] = [] if read_only else sorted(auto.keys()-held)
        option["review_ids"] = [] if read_only else sorted(set(summary["ambiguous"])-held)
        option["deferred"] = sorted(k for k,v in pending.items()
                                    if v["code"] in ("calculation_failed","search_limited"))
        if keep and operation=="R" and not positions:
            option["seed"] = sorted(keep)
        if moves is not None:
            option["seed"] = sorted(keep)
            option["moves"] = [dict(kind=k, atom=i) for k,i in sorted(moves)]
            if option["lost"] or option["lost_baseline"] or not option["gained"]:
                raise ValueError("未在保留原有匹配和基准的同时增加唯一还原编号。")
        option["x_atoms"] = [i+1 for i in sorted(positions)]
        option["boundary"] = [[b.GetBeginAtomIdx()+1, b.GetEndAtomIdx()+1] for b in mol.GetBonds()
                              if keep and (b.GetBeginAtomIdx() in keep) != (b.GetEndAtomIdx() in keep)]
        if (use_model and moves is None and keep and operation in ("R", "X", "R+X", "refine")
                and pending and body.operation == "suggest"
                and all(label.startswith("R") or label.startswith("X") for label in labels)):
            actions = list(_moves(mol, keep, positions, set(body.flexible), changes, set(view["differences"]), set(body.lock)))[:8]
            option["next_moves"] = [a for a, _, _ in actions]
            for action, kept, xs in actions:
                graph_moves[option["id"], action["id"]] = (kept, xs)
        proposals.append(option)
        if auto and pending and not positions and not parent:
            paths.append((option, auto, pending))
        return option

    with_errors = (ValueError, RuntimeError, Stage1Conflict)
    limited = False
    for op, keep, positions, label, reason in candidates:
        if len(proposals) >= 12 or monotonic()-start >= budget:
            limited = True
            break
        try:
            if set(body.lock)-keep and not (op in {"link","length"} and whole-keep == set(body.bridge)):
                raise ValueError("切口将移除已锁定的原子，原选区保持不变。")
            marked, domains = _mark(mol, positions)
            if keep == whole:
                core = validated_formula_smiles(marked, len(domains))
            else:
                core = selection_candidate(marked, keep, label)["core"]
            group = dict(core=core, x_sites=len(domains), atom_choices=domains or None)
            atom_variable_positions(molecule(core), len(domains), atom_choices=domains or None)
            parent = next((o for o in proposals if op == "R+X" and o["operation"] == "R"
                           and set(o["atoms"]) == {i+1 for i in whole-keep}), None)
            add(group, op, reason, whole-keep | positions, positions, parent, keep)
        except with_errors as exc:
            rejected.append(dict(reason=reason, conflict=str(exc) if not isinstance(exc, RuntimeError) else "结构无法安全切分。"))
    if body.operation == "suggest":
        valid = sum(not r["problems"] for r in rows)
        if monotonic()-start < budget and max((len(p["matched"]) for p in proposals), default=0) < valid:
            try:
                for core, label, atoms, parent in _second_pass(mol, set(body.lock)|set(body.selected), rows, proposals):
                    if monotonic()-start >= budget:
                        limited = True
                        break
                    change = dict(core=core, x_sites=0, atom_choices=None)
                    detail = "允许连接段用 L 表示" if label == "L" else f"将连续碳链试设为 {label}"
                    add(change, "refine", detail+"，同时在另一侧单键设置 R 位，保留两端和环系",
                        atoms, set(), parent, whole-atoms)
            except with_errors as exc:
                rejected.append(dict(reason="继续分析链长与末端取代基", conflict=str(exc)
                                     if not isinstance(exc, RuntimeError) else "未能确认两个切口的对应关系。"))
        for prior, auto, pending in sorted(paths, key=lambda p: -len(p[1]))[:2]:
            if monotonic()-start >= budget:
                limited = True
                break
            # A certified follow-up on the unresolved subset must still preserve the full batch.
            if body.lock or body.selected or prior.get("held"):
                continue
            trial = {**prior["group"], "auto": auto, "pending": [dict(item, id=k) for k, item in pending.items()]}
            more = suggest_missing_site(trial, rows)
            if more:
                try:
                    group = {k: more.get(k) for k in ("core", "atom_choices", "x_sites")}
                    add(group, "refine", more["reason"], [], set(), prior)
                except with_errors as exc:
                    rejected.append(dict(reason=more["reason"], conflict=str(exc)))
    if body.operation in ("suggest","extend"):
        limited |= continue_series(mol, body, rows, paths, proposals, rejected, add, start+budget)
    proposals.sort(key=lambda o: (len(o["lost_baseline"]),len(o["lost"]),-len(o["ready_ids"]),
                                  -len(o["matched"]),-o["fixed"],len(o["labels"])))
    agent = rank_proposals(proposals, before_send) if proposals and body.use_model else None
    trace = []
    for turn in range(body.rounds):
        if not agent or not agent.get("next"):
            break
        parent = next(o for o in proposals if o["id"] == agent["action"])
        kept, xs = graph_moves[parent["id"], agent["next"]]
        try:
            marked, domains = _mark(mol, xs)
            core = (validated_formula_smiles(marked, len(domains)) if kept == whole
                    else selection_candidate(marked, kept, None)["core"])
            group = dict(core=core, x_sites=len(domains), atom_choices=domains or None)
            atom_variable_positions(molecule(core), len(domains), atom_choices=domains or None)
            known = next((o for o in proposals if o["group"] == group), None)
            if not known:
                add(group, "refine", "继续试算 " + agent["next"], whole-kept | xs, xs, parent, kept)
            step = known or next((o for o in proposals if o["group"] == group), None)
            if not step:
                raise ValueError("本轮动作未产生新的有效候选。")
            extra = set(step["matched"])-set(parent["matched"])
            if not extra or set(parent["matched"])-set(step["matched"]) or step["lost_baseline"]:
                if not known:
                    proposals.pop()
                raise ValueError("未能在保留已有还原编号的同时增加覆盖，保留前一步。")
            trace.append(dict(turn=turn+1, previous=parent["id"], action=step["id"], move=agent["next"],
                              gained=sorted(extra), remaining=len(step["ambiguous"])+len(step["unresolved"])))
            agent.update(action=step["id"], previous=parent["id"], gained=sorted(extra), trace=trace)
        except with_errors as exc:
            agent["stopped"] = str(exc) if not isinstance(exc, RuntimeError) else "未能验证后续动作，保留前一步。"
            break
        # Any subsequent request is restricted to the newly proven step. The model
        # cannot jump to a different branch or supply arbitrary structure strings.
        if (turn+1 >= body.rounds or not step.get("next_moves") or not trace[-1]["remaining"]
                or step["lost"] or not before_send()):
            break
        reply = rank_proposals([step], before_send)
        if reply.get("warning"):
            agent["followup_warning"] = reply["warning"]
            break
        if not reply.get("next"):
            break
        agent = reply
        agent["trace"] = trace
    return dict(proposals=proposals, rejected=rejected, baseline=sorted(baseline), agent=agent,
                boundary=boundary, invalid=invalid, limited=limited, read_only=read_only,
                locked_ids=sorted({i for lock in locks for i in lock["ids"]}))


def view_key(rows, line):
    return next(r["key"] for r in rows if r["line"] == line)
