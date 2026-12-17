"""Preview a demonstrated bond cut, then commit the recalculated server plan."""
from base64 import b64encode
from copy import deepcopy
from typing import Literal

from fastapi import Depends, HTTPException
from pydantic import Field
from rdkit import Chem, rdBase
from rdkit.Chem.Draw import rdMolDraw2D

from .chemistry import (atom_variable_count, core_site_labels, linked_r_layout, molecule,
                        rebuild, validated_formula_smiles)
from .contracts import Revision, Strict
from .linked_r_batch import _cut_bond_pair, split_connection, split_fragments
from .stage1_changes import edit_alignment, normalize_evidence, summarize_change
from .stage1_decisions import decisions_for
from .stage1_mutations import combo_key
from .work import calculate


class Target(Strict):
    line: int = Field(ge=1, strict=True)
    group: str = Field(min_length=1, max_length=100)
    slot: str = Field(pattern=r"^R[1-9]\d{0,8}$")


class Cut(Target):
    bond: int = Field(ge=0, strict=True)
    scope: Literal["one", "identical", "proximal"]


def _connection(group, slot):
    core = molecule(group["core"])
    if group.get("combinations") is not None or group.get("sub_definitions") or group.get("partial_evidence"):
        raise ValueError("本图含显式组合、嵌套定义或未完成的归属。请在高级编辑中核对，避免覆盖原限定。")
    if linked_r_layout(core):
        edge = split_connection(core)
        if slot not in (edge.near_site, edge.far_site) or edge.bond_type != "SINGLE":
            raise ValueError("这里只支持调整同一对相连变量之间的单键。")
        return group["core"], edge, True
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
                for site in (edge.near_site, edge.far_site)]
        if not all(pair):
            raise ValueError("没有完整的相连取值。")
        combined = Chem.CombineMols(*(molecule(s.split("=", 1)[1]) for s in pair))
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
        pair = _cut_bond_pair(fragment, bond.GetIdx(), edge)
        if pair:
            yield bond, pair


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
        choices.append(dict(bond=bond.GetIdx(), near=near, far=far,
                            x=50*(a.x+b.x)/width, y=50*(a.y+b.y)/height))
    if not choices:
        raise ValueError("当前片段没有可拆分的非环单键。氢、直连和环内键不会自动拆开。")
    drawer.FinishDrawing()
    return dict(image=b64encode(drawer.GetDrawingText()).decode(), choices=choices, linked=linked,
                near=labels[edge.anchor], far=labels[int(edge.far_site[1:])])


def _proposal(rules, group, records, prior, key, body, locked, config, fragment):
    new_core, edge, linked = config
    chosen = next((pair for bond, pair in _options(fragment, edge) if bond.GetIdx() == body.bond), None)
    if not chosen:
        raise ValueError("所选键不属于该片段的可用切口。")
    verified = set(prior["verified_ids"])
    source = Chem.MolToSmiles(fragment)
    targets = {row["id"]: row["key"] for row in records if not row["problems"]}
    updates, skipped, changes = {}, [], []
    for identifier, parts in group["assignments"].items():
        if body.scope == "one" and identifier != key:
            continue
        try:
            other, ordinary = _fragment(parts, edge, linked)
            identical = Chem.MolToSmiles(other) == source
            if body.scope == "identical" and not identical:
                continue
            if identifier in locked:
                raise ValueError("已锁定，保留原切口")
            if identifier not in verified or identifier not in targets:
                raise ValueError("原稿尚未验证还原")
            if identical:
                near, far = chosen
            else:
                # Only an identical proximal structure and a unique distal result may propagate.
                options = split_fragments(other, edge, allow_hydrogen=False).get(chosen[0], set())
                if len(options) != 1:
                    raise ValueError("无唯一的同侧片段，未套用")
                near, far = chosen[0], next(iter(options))
            updated = [*ordinary, f"{edge.near_site}={near}", f"{edge.far_site}={far}"]
            if linked and combo_key(updated) == combo_key(parts):
                raise ValueError("与当前切口相同")
            if rebuild(new_core, updated, x_sites=atom_variable_count(group),
                       atom_choices=group.get("atom_choices")) != targets[identifier]:
                raise ValueError("原分子还原不一致")
            updates[identifier] = updated
            changes.append(dict(id=identifier, near=near, far=far))
        except (ValueError, RuntimeError) as exc:
            skipped.append(dict(id=identifier, reason=str(exc)))
    if key not in updates:
        raise ValueError(next((item["reason"] for item in skipped if item["id"] == key), "无法调整当前切口。"))
    draft = deepcopy(rules)
    target = next(g for g in draft["groups"] if g["name"] == group["name"])
    fork = not linked and len(updates) < len(group["assignments"])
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
    draft["reason"] = f"调整相连变量切口，以 {key} 为示范，处理 {len(updates)} 条"
    return draft, changes, skipped, fork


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
        return source, rules, records, prior, group, key, config, fragment

    @api.post(path)
    def catalog(project: str, revision: str, body: Target, user=Depends(current)):
        *_, config, fragment = context(project, revision, body, user)
        return _catalog(fragment, config[1], core_site_labels(config[0]), config[2])

    @api.post(path+"/preview")
    def preview(project: str, revision: str, body: Cut, user=Depends(current)):
        source, rules, records, prior, group, key, config, fragment = context(project, revision, body, user)
        with edits.store.connection() as db:
            locked = {d["id"] for d in decisions_for(db, revision) if d["kind"] == "lock"}
        draft, changes, skipped, fork = _proposal(rules, group, records, prior, key, body, locked, config, fragment)
        draft["parent_id"] = revision
        draft = Revision.model_validate(draft).model_dump()
        normalize_evidence(draft)
        result = calculate(records, draft, [], lambda _: None, alignment=edit_alignment(rules, draft, prior))
        impact = summarize_change(rules, draft, prior, result, len(records), force=True, records=records)
        if impact["lost"] or any(c["id"] not in result["verified_ids"] for c in changes):
            raise ValueError("整稿检查发现原分子无法还原，未生成可保存的预览。")
        plan = dict(summary=impact, rules=draft, outcome=result)
        owner = edits.commits.owner(project, revision, user, "changes")
        ticket = edits.commits.put(owner, source, "revision.workspace_cut", {"strict": plan})
        return {**ticket, "changes": changes, "skipped": skipped, "fork": fork, "core": config[0]}
