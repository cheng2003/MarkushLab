"""Preview a demonstrated bond cut, then commit the recalculated server plan."""
from base64 import b64encode
from copy import deepcopy
from typing import Literal

from fastapi import Depends, HTTPException
from pydantic import Field, StrictInt
from rdkit import Chem, rdBase
from rdkit.Chem.Draw import rdMolDraw2D

from .chemistry import (atom_variable_count, core_site_labels, linked_r_layout, molecule,
                        rebuild, validated_formula_smiles)
from .contracts import Revision, Strict
from .linked_topology import cut_bond_pair
from .linked_r_batch import split_connection, chain_sites, split_fragments
from .workspace_advice import can_advise
from .workspace_agent import advise, features, guard
from .workspace_chain import extend, partition, segments, rooted_edges, propagate_tree
from .storage import encode, fingerprint
from .stage1_changes import edit_alignment, normalize_evidence, summarize_change
from .stage1_decisions import decisions_for
from .stage1_drawing import assignment_owner, drawing_key, history_for, _exceptions
from . import structure_locks
from .stage1_mutations import combo_key
from .work import calculate


class Target(Strict):
    line: int = Field(ge=1, strict=True)
    group: str = Field(min_length=1, max_length=100)
    slot: str = Field(pattern=r"^R[1-9]\d{0,8}$")


class Advice(Target):
    goal: Literal["none", "near_ring", "far_ring", "split", "reverse"] = "none"


GOALS = {"none": "比较取代基切口及套用范围", "near_ring": "所有环都在靠近母核的一侧",
         "far_ring": "所有环都在远离母核的一侧", "split": "所有环靠母核且所有羰基在远端",
         "reverse": "所有羰基靠母核且所有环在远端"}


def _goals(near, far):
    matches = ["none"]
    for a, b, goal, split in [(near, far, "near_ring", "split"), (far, near, "far_ring", "reverse")]:
        if a["rings"] and not b["rings"]:
            matches.append(goal)
            if b["carbonyl"] and not a["carbonyl"]:
                matches.append(split)
    return matches


class Cut(Target):
    bond: int = Field(ge=0, strict=True)
    additional: list[StrictInt] = Field(default_factory=list, max_length=11)
    basis: str | None = None
    scope: Literal["one", "identical", "proximal", "group", "all"]


def _connection(group, slot):
    core = molecule(group["core"])
    if group.get("combinations") is not None or group.get("sub_definitions") or group.get("partial_evidence"):
        raise ValueError("本图含显式组合、嵌套定义或未完成的归属。请在高级编辑中核对，避免覆盖原限定。")
    if linked_r_layout(core):
        edges = rooted_edges(core)
        if not edges or slot not in chain_sites(edges) or any(e.bond_type != "SINGLE" for e in edges):
            raise ValueError("请选择由一个母核连接端出发的单键变量链或分支。多端、闭环结构需单独核对。")
        return group["core"], edges[0], edges
    port = int(slot[1:])
    labels = core_site_labels(core)
    atom = next((a for a in core.GetAtoms() if not a.GetAtomicNum() and a.GetAtomMapNum() == port), None)
    if not atom or atom.GetDegree() != 1 or atom.GetIsotope() or atom.GetBonds()[0].GetBondType() != Chem.BondType.SINGLE:
        raise ValueError("请从一个单端、单键连接的普通取代位开始。")
    free = next((n for n in range(1, 1000) if n not in labels and f"R{n}" not in labels.values()), None)
    if not free:
        raise ValueError("没有可用的取代位编号。")
    modified = Chem.RWMol(core)
    far = Chem.Atom(0)
    far.SetAtomMapNum(free)
    modified.AddBond(atom.GetIdx(), modified.AddAtom(far), Chem.BondType.SINGLE)
    Chem.SanitizeMol(modified)
    new_core = validated_formula_smiles(modified, x_sites=atom_variable_count(group))
    return new_core, split_connection(molecule(new_core)), False


def _fragment(parts, edge, linked):
    if linked:
        pair = [next((p for p in parts if p.startswith(site + "=")), None)
                for site in chain_sites(linked)]
        if not all(pair):
            raise ValueError("没有完整的相连取值。")
        combined = molecule(pair[0].split("=", 1)[1])
        for part in pair[1:]:
            combined = Chem.CombineMols(combined, molecule(part.split("=", 1)[1]))
        with rdBase.BlockLogs():
            joined = Chem.molzip(combined)
            if Chem.SanitizeMol(joined, catchErrors=True):
                raise ValueError("原切口不能无损合并。")
            fragment = molecule(Chem.MolToSmiles(Chem.RemoveHs(joined)))
        ordinary = [s for s in parts if s not in pair]
    else:
        matches = []
        for part in parts:
            if "=" in part and part.startswith("X"):
                continue
            mol = molecule(part)
            if mol is None:
                continue
            ports = [a.GetAtomMapNum() for a in mol.GetAtoms() if not a.GetAtomicNum()]
            if ports == [edge.anchor]:
                matches.append((part, mol))
        if len(matches) != 1:
            raise ValueError("请选择单个独立片段。联合成环或多端片段不能按单端拆分。")
        term, fragment = matches[0]
        ordinary = [s for s in parts if s != term]
    if not fragment or len(Chem.GetMolFrags(fragment)) != 1 or [
            a.GetAtomMapNum() for a in fragment.GetAtoms() if not a.GetAtomicNum()] != [edge.anchor]:
        raise ValueError("片段的连接端不完整。")
    return fragment, ordinary


def _options(fragment, edge):
    for bond in fragment.GetBonds():
        if (bond.IsInRing() or bond.GetBondType() != Chem.BondType.SINGLE
                or min(bond.GetBeginAtom().GetAtomicNum(), bond.GetEndAtom().GetAtomicNum()) <= 1):
            continue
        pair = cut_bond_pair(fragment, bond.GetIdx(), edge)
        if pair:
            yield bond, pair


def _basis(fragment, target, revision):
    return fingerprint(encode([revision, target.line, target.group, target.slot, Chem.MolToMolBlock(fragment)]))


def _catalog(fragment, edge, labels, linked):
    width, height = 840, 340
    drawer = rdMolDraw2D.MolDraw2DCairo(width, height)
    options = drawer.drawOptions()
    options.padding = .13
    options.bondLineWidth = 3
    for atom in fragment.GetAtoms():
        if not atom.GetAtomicNum():
            options.atomLabels[atom.GetIdx()] = "*"
    drawer.DrawMolecule(fragment)
    choices = []
    for bond, (near, far) in _options(fragment, edge):
        a, b = (drawer.GetDrawCoords(i) for i in (bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()))
        _, atoms, _ = partition(fragment, [bond.GetIdx()])
        left, right = features(near), features(far)
        choices.append(dict(bond=bond.GetIdx(), near=near, far=far, atoms=atoms, goals=_goals(left, right),
                            left=left, right=right,
                            x=50*(a.x+b.x)/width, y=50*(a.y+b.y)/height))
    if not choices:
        raise ValueError("当前片段没有可拆分的非环单键。氢、直连和环内键不会自动拆开。")
    points = [(drawer.GetDrawCoords(i).x, drawer.GetDrawCoords(i).y) for i in range(fragment.GetNumAtoms())]
    lines = [(b.GetBeginAtomIdx(), b.GetEndAtomIdx()) for b in fragment.GetBonds()]
    drawer.FinishDrawing()
    return dict(image=b64encode(drawer.GetDrawingText()).decode(), choices=choices, linked=bool(linked),
                points=points, lines=lines, minimum=len(linked or ()) or 1, agent=can_advise("assignments"), goals=GOALS,
                near=labels[edge.anchor], far=labels[int(edge.far_site[1:])])


def _protections(edits, revision):
    with edits.store.connection() as db:
        return ({d["id"] for d in decisions_for(db, revision) if d["kind"] == "lock"},
                history_for(db, revision), structure_locks.for_revision(db, revision))


def _proposal(rules, group, records, prior, key, body, protections, config, fragment):
    locked, history, locks = protections
    new_core, edge, linked = config
    bonds = [body.bond, *body.additional]
    ordered, atoms, parents = partition(fragment, bonds)
    new_core, edges = extend(new_core, group, parents)
    selected, atoms = segments(fragment, ordered, atoms, edges)
    branched = len(set(parents)) < len(parents)
    sites = chain_sites(edges)
    verified = set(prior["verified_ids"])
    source = Chem.MolToSmiles(fragment)
    targets = {row["id"]: row["key"] for row in records if not row["problems"]}
    updates, skipped, changes = {}, [], []
    others = {k for g in rules["groups"] if g["name"] != group["name"] for k in g["assignments"]}
    for identifier, parts in group["assignments"].items():
        if body.scope == "one" and identifier != key:
            continue
        try:
            other, ordinary = _fragment(parts, edge, linked)
            identical = Chem.MolToSmiles(other) == source
            if body.scope == "identical" and not identical:
                continue
            if identifier in others:
                raise ValueError("同一编号存在多组归属，请先核对归属")
            if identifier in locked:
                raise ValueError("已锁定，保留原切口")
            if identifier != key and history.get(identifier, {}).get("chosen"):
                raise ValueError("已有人工确认的归属，请单独调整")
            if identifier not in verified or identifier not in targets:
                raise ValueError("原稿尚未验证还原")
            if identical:
                values = selected
            elif body.scope in {"group", "all"}:
                from .workspace_chain import broad_cut
                values = broad_cut(other, selected, edges)
            elif branched:
                values = propagate_tree(other, selected, edges)
            else:
                # Every demonstrated proximal segment must have exactly one possible continuation.
                values = []
                for part, edge_i in zip(selected[:-1], edges, strict=True):
                    options = split_fragments(other, edge_i, allow_hydrogen=False).get(part, set())
                    if len(options) != 1:
                        raise ValueError("无唯一的同侧片段，未套用")
                    tail = next(iter(options))
                    values.append(part)
                    other = molecule(tail)
                values.append(tail)
            updated = [*ordinary, *(f"{slot}={value}" for slot, value in zip(sites, values, strict=True))]
            if linked and combo_key(updated) == combo_key(parts):
                raise ValueError("与当前切口相同")
            if rebuild(new_core, updated, x_sites=atom_variable_count(group),
                       atom_choices=group.get("atom_choices")) != targets[identifier]:
                raise ValueError("原分子还原不一致")
            updates[identifier] = updated
            changes.append(dict(id=identifier, near=values[0], far=values[-1], values=values))
        except (ValueError, RuntimeError) as exc:
            skipped.append(dict(id=identifier, reason=str(exc)))
    if key is None and not updates:
        return rules, changes, skipped, False, None, []
    if key is not None and key not in updates:
        raise ValueError(next((item["reason"] for item in skipped if item["id"] == key), "无法调整当前切口。"))
    draft = deepcopy(rules)
    target = next(g for g in draft["groups"] if g["name"] == group["name"])
    fork = (not linked or len(edges) != len(linked)) and len(updates) < len(group["assignments"])
    if fork:
        if draft.get("scheme") == "unique" or any(c["groups"] is not None or c["combinations"] for c in draft["claims"]):
            raise ValueError("另组会改变单一通式或明确限定的条款，请先在高级编辑中核对。")
        names = {g["name"] for g in draft["groups"]}
        name = next(f"{group['name'][:80]} · 拆分 {i}" for i in range(1, len(names)+2)
                    if f"{group['name'][:80]} · 拆分 {i}" not in names)
        target["assignments"] = {k: v for k, v in target["assignments"].items() if k not in updates}
        draft["groups"].append({**target, "name": name, "core": new_core, "assignments": updates})
    else:
        if any(group["name"] in c["combinations"] for c in draft["claims"]):
            raise ValueError("该通式含从属组合限定，需先在高级编辑中核对。")
        target["core"] = new_core
        target["assignments"].update(updates)
    if conflict := structure_locks.conflict(locks, draft["groups"]):
        raise ValueError(conflict)
    draft["reason"] = f"调整相连变量切口，以 {key} 为示范，处理 {len(updates)} 条"
    labels = core_site_labels(molecule(new_core))
    split = [dict(label=labels[int(site[1:])], value=v, atoms=block, features=features(v),
                  parent=labels[int(sites[parents[i-1]][1:])] if i else "母核", branched=branched)
             for i, (site, v, block) in enumerate(zip(sites, selected, atoms, strict=True))]
    return draft, changes, skipped, fork, new_core, split


def _other_groups(draft, rules, group, records, prior, body, protections, fragment):
    """Rebuild the demonstration on each target graph. Never reuse a foreign bond index or port."""
    label = core_site_labels(molecule(group["core"]))[int(body.slot[1:])]
    changed, retained, applied = [], [], []
    for candidate in rules["groups"]:
        name = candidate["name"]
        if name == group["name"]:
            continue
        try:
            ports = [n for n, text in core_site_labels(molecule(candidate["core"])).items() if text == label]
            if len(ports) != 1:
                raise ValueError("找不到唯一同名变量 " + label)
            slot = "R" + str(ports[0])
            config = _connection(candidate, slot)
            demo = Chem.Mol(fragment)
            root, = (a for a in demo.GetAtoms() if not a.GetAtomicNum())
            root.SetAtomMapNum(config[1].anchor)
            updated, changes, skipped, fork, core, _ = _proposal(
                draft, candidate, records, prior, None, body.model_copy(update={"slot": slot}),
                protections, config, demo)
            if core:
                draft = updated
                applied.append(dict(name=name, core=core, fork=fork, count=len(changes)))
                changed.extend(dict(c, group=name) for c in changes)
            retained.extend(dict(s, group=name) for s in skipped)
        except (ValueError, RuntimeError) as exc:
            retained.extend(dict(id=k, group=name, reason=str(exc)) for k in candidate["assignments"])
    return draft, changed, retained, applied


def install_cuts(api, edits, current):
    path = "/api/projects/{project}/revisions/{revision}/workspace/cuts"

    def context(project, revision, body, user):
        source, rules, records, prior, _ = edits.snapshot(project, revision, user)
        if source.reviewed_at:
            raise HTTPException(409, "已审核的版本不能修改切口。")
        group = next((g for g in rules["groups"] if g["name"] == body.group), None)
        key = next((r["id"] for r in records if r["line"] == body.line and not r["problems"]), None)
        if not group or not key or key not in group["assignments"] or key not in prior["verified_ids"]:
            raise ValueError("请选择已验证还原的取代基。")
        config = _connection(group, body.slot)
        fragment, _ = _fragment(group["assignments"][key], *config[1:])
        if isinstance(body, Cut) and body.basis is not None and body.basis != _basis(fragment, body, revision):
            raise HTTPException(409, "片段依据已变化，请重新打开切口图。")
        return source, rules, records, prior, group, key, config, fragment

    @api.post(path)
    def catalog(project: str, revision: str, body: Target, user=Depends(current)):
        *_, config, fragment = context(project, revision, body, user)
        return dict(**_catalog(fragment, config[1], core_site_labels(config[0]), config[2]),
                    basis=_basis(fragment, body, revision))

    @api.post(path+"/advise")
    def suggest(project: str, revision: str, body: Advice, user=Depends(current)):
        source, rules, records, prior, group, key, config, fragment = context(project, revision, body, user)
        protections = _protections(edits, revision)
        options = [(bond, features(near), features(far)) for bond, (near, far) in _options(fragment, config[1])]
        options = [(bond, near, far) for bond, near, far in options if body.goal in _goals(near, far)]
        if len(options) > 32 or len(options) * len(group["assignments"]) > 2400 or len(config[2] or ()) > 1:
            return {"warning": "多段链或大批次请直接示范切口并预览，未发送模型请求。"}
        candidates = []
        for bond, near, far in options:
            scopes = {}
            for scope in ("one", "identical", "proximal"):
                request = Cut(**body.model_dump(exclude={"goal"}), bond=bond.GetIdx(), scope=scope)
                try:
                    _, changes, _, _, _, _ = _proposal(
                        rules, group, records, prior, key, request, protections, config, fragment)
                except ValueError:
                    continue
                if len(changes) not in scopes.values():
                    scopes[scope] = len(changes)
            if scopes:
                candidates.append(dict(id=bond.GetIdx(), scopes=scopes,
                                       facts=dict(near=near, far=far)))
        task = ("选择取代基切口及套用范围。用户要求" + GOALS[body.goal] +
                "。候选已经按用户要求筛选，只有一个满足时可优先建议核对该项")
        reply = advise(candidates, guard(edits, project, revision, user, source), feature="assignments", task=task)
        return dict(**reply, basis=_basis(fragment, body, revision))

    @api.post(path+"/preview")
    def preview(project: str, revision: str, body: Cut, user=Depends(current)):
        source, rules, records, prior, group, key, config, fragment = context(project, revision, body, user)
        protections = _protections(edits, revision)
        draft, changes, skipped, fork, core, split = _proposal(rules, group, records, prior, key, body, protections, config, fragment)
        if body.scope in {"group", "all"}:
            for item in changes + skipped:
                item["group"] = group["name"]
        applied = [dict(name=group["name"], core=core, fork=fork, count=len(changes))]
        if body.scope == "all":
            draft, other, kept, extra = _other_groups(draft, rules, group, records, prior, body, protections, fragment)
            changes.extend(other)
            skipped.extend(kept)
            applied.extend(extra)
            fork = any(a["fork"] for a in applied)
            draft["reason"] = f"以 {key} 为示范跨通式调整切口，处理 {len(applied)} 组 {len(changes)} 条"
        draft["parent_id"] = revision
        draft = Revision.model_validate(draft).model_dump()
        normalize_evidence(draft)
        result = calculate(records, draft, [], lambda _: None, alignment=edit_alignment(rules, draft, prior))
        impact = summarize_change(rules, draft, prior, result, len(records), force=True, records=records)
        if impact["lost"] or any(c["id"] not in result["verified_ids"] for c in changes):
            raise ValueError("整稿检查发现原分子无法还原，未生成可保存的预览。")
        # Treat an explicitly accepted cut as a lesson. A later batch operation may never
        # overwrite it silently, even if the user chose not to lock this molecule.
        history = protections[1]
        teaching = {}
        for change in changes:
            identifier = change["id"]
            target, = [g for g in draft["groups"] if identifier in g["assignments"]]
            signature = drawing_key(target)
            teaching[identifier] = dict(drawing=signature, chosen=list(combo_key(target["assignments"][identifier])),
                                        before=assignment_owner(rules["groups"], identifier),
                                        **_exceptions(history.get(identifier, {}), release=signature))
        plan = dict(summary=impact, rules=draft, outcome=result, teaching=teaching)
        owner = edits.commits.owner(project, revision, user, "changes")
        ticket = edits.commits.put(owner, source, "revision.workspace_cut", {"strict": plan})
        return {**ticket, "changes": changes, "skipped": skipped, "fork": fork, "core": core, "split": split, "applied": applied}
