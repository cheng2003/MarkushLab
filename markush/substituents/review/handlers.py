"""HTTP endpoints and shared entry points for the saved review and its exports."""
from markush.errors import InvalidInput
from base64 import b64encode
from collections import defaultdict
from copy import deepcopy
import re

from fastapi import Depends, File, Form, HTTPException, UploadFile
from pydantic import Field, TypeAdapter, ValidationError
from rdkit.Chem.Draw import rdMolDraw2D

from ..matching.uncertainty import UNRESOLVED_COMPETITOR, competitor_evidence
from . import recovery as workspace_recovery
from ...chemistry import (CHAIN_LENGTH_LABEL, CUSTOM_VAR_LABEL, _svg_ring_labels, atom_variable_count,
                          core_site_labels, draw_variable_labels, molecule, ring_labels, validated_formula_smiles)
from ...contracts import Strict
from markush.api.formulas.selection import Choices
from markush.revisions.changes import edit_alignment, summarize_change
from markush.revisions.decisions import decisions_for
from markush.formulas.names import available_r, occupied_names, variable_locations as name_positions
from ...storage import audit, decode
from ...work import calculate
from markush.formulas.designs.intake import inspect_formula
from markush.formulas.designs.sites import ResolveFormula, resolve_sites
from . import fragments as workspace_fragments, matrix
from .basis import read_review_basis, review_basis
from .joint_values import display_review
from .proof import bind_sources
from .stereo import StereoPreference, stereo_preference, update as update_stereo
from .terms import SPECIAL, connection_directions as _directions, value_text
from .word import InvalidVariables, ReviewConflict, variable_word as render_variable_word


def variable_word(snapshot, body):
    try:
        return render_variable_word(snapshot, body)
    except ReviewConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except InvalidVariables as exc:
        raise HTTPException(422, str(exc)) from exc


class Organize(Strict):
    group: str = Field(min_length=1, max_length=100)
    only: bool = Field(strict=True)


class Rename(Strict):
    group: str = Field(min_length=1, max_length=100)
    slot: str = Field(pattern=r"^R[1-9]\d{0,8}$")
    label: str = Field(min_length=1, max_length=12)


class Selection(Strict):
    # FastAPI qualifies this name to distinguish it from the comparison Selection.

    digest: str = Field(min_length=1, max_length=100)
    variables: list[str] = Field(min_length=1, max_length=1000)
    editable: bool = False
    actual: bool = False


def review_data(records, rules, result, decisions):
    try:
        return matrix.review_data(records, rules, result, decisions)
    except matrix.StaleReview as exc:
        raise HTTPException(409, str(exc)) from exc


def current_base(db, project, revision, user, access, scoped, stale):
    state = access(db, project, user)
    row = scoped(db, "revisions", project, revision)
    if row["stage"] != 1 or row["batch_id"] != state["batch_id"] or state["head_id"] != revision:
        raise HTTPException(409, stale)
    return row


def bound_review(records, rules, checked, decisions, *, projection_cache=None, scope=None):
    """Build fresh columns per consumer. Proposed edits supply their own unsaved evidence."""
    data = review_data(records, rules, checked, decisions)
    bind_sources(data["variables"], checked, rules["groups"])
    workspace_fragments.bind_fragments(data, records, rules, checked, projection_cache=projection_cache, scope=scope)
    return data


def install_review(api, edits, current, access, scoped, word_attachment):
    store = edits.store
    projection_cache = workspace_fragments.SavedProjection()
    workspace_recovery.install(api, edits, current)

    @api.post("/api/workspace/formula/resolve")
    def resolve(body: ResolveFormula, user=Depends(current)):
        return resolve_sites(body)

    def recognize(file, atom_choices, source=None):
        try:
            choices = TypeAdapter(Choices).validate_json(atom_choices) if atom_choices else None
        except ValidationError as exc:
            raise InvalidInput("X 位取值格式无效，请逐一核对原子变量。") from exc
        return inspect_formula(file.filename or "", file.file.read(1024 * 1024 + 1), choices, reopen=source)

    from markush.projects import recent_formulas
    recent_formulas.install(api, store, current, access, recognize)

    @api.post("/api/workspace/formula")
    def read_formula(file: UploadFile = File(...), atom_choices: str | None = Form(None, max_length=2048),
                     user=Depends(current)):
        return recognize(file, atom_choices)

    def read(project, revision, user):
        with store.connection() as db:
            db.execute("BEGIN")
            row = current_base(db, project, revision, user, access, scoped, "当前基础稿已更新，请重新读取。")
            basis = read_review_basis(db, project, revision, row, edits.assessments, scoped)
        return bound_review(*basis, projection_cache=projection_cache, scope=(user["id"], project, revision))

    path = "/api/projects/{project}/revisions/{revision}/workspace/variables"

    @api.get("/api/projects/{project}/revisions/{revision}/workspace/figures/{index}")
    def variable_locations(project: str, revision: str, index: int, monochrome: bool = False, user=Depends(current)):
        with store.connection() as db:
            db.execute("BEGIN")
            row = current_base(db, project, revision, user, access, scoped, "当前版本已变化，请重新载入。")
            groups = decode(row["data"])["groups"]
        if index < 0 or index >= len(groups):
            raise HTTPException(404, "没有这张通式。")
        formula = groups[index]
        mol = molecule(formula["core"])
        count = atom_variable_count(formula)
        drawer = rdMolDraw2D.MolDraw2DSVG(680, 410)
        options = drawer.drawOptions()
        if monochrome:
            options.useBWAtomPalette()
        options.clearBackground = False
        options.padding = .13
        options.bondLineWidth = 2.5
        draw_variable_labels(mol, options, x_sites=count)
        drawer.DrawMolecule(mol)
        drawer.FinishDrawing()
        positions = []
        labels = core_site_labels(mol)
        for atom in mol.GetAtoms():
            n = atom.GetAtomMapNum()
            if not n or (atom.GetAtomicNum() and n > count):
                continue
            slot = ("X" if atom.GetAtomicNum() else "R")+str(n)
            coordinate = drawer.GetDrawCoords(atom.GetIdx())
            anchors = []
            for neighbor in atom.GetNeighbors():
                if not atom.GetAtomicNum():
                    point = drawer.GetDrawCoords(neighbor.GetIdx())
                    anchors.append([round(point.x, 2), round(point.y, 2)])
            positions.append(dict(key=f"{index}/{slot}", label=slot if atom.GetAtomicNum() else labels[n],
                                  anchors=anchors,
                                  x=round(coordinate.x, 2), y=round(coordinate.y, 2)))
        svg = _svg_ring_labels(drawer.GetDrawingText(), ring_labels(mol))
        return {"sites": positions, "svg": b64encode(svg.encode()).decode("ascii")}

    @api.get(path)
    def variables(project: str, revision: str, user=Depends(current)):
        data = display_review(read(project, revision, user))
        with store.connection() as db:
            db.execute("BEGIN")
            row = current_base(db, project, revision, user, access, scoped, "当前基础稿已更新，请重新读取。")
            return {**data, **workspace_recovery.evidence(db, project, revision, decode(row["data"]), data["rows"])}

    @api.put(path+"/stereo")
    def set_stereo(project: str, revision: str, body: StereoPreference, user=Depends(current)):
        with store.connection(write=True) as db:
            row = current_base(db, project, revision, user, access, scoped, "当前基础稿已更新，请刷新后重试。")
            batch = row["batch_id"]
            if row["reviewed_at"]:
                raise HTTPException(409, "此稿已审核，请建立新版本后调整构型提醒。")
            update_stereo(db, project, batch, user["id"], body, lambda: bound_review(
                *read_review_basis(db, project, revision, row, edits.assessments, scoped))["rows"])
        return variables(project, revision, user)

    @api.post(path+"/organize")
    def organize(project: str, revision: str, body: Organize, user=Depends(current)):
        from markush.substituents.drawing.catalog import _eligible, _formula, catalog, drawing_context, history_for
        source, rules, records, prior, _ = edits.snapshot(project, revision, user)
        if source.reviewed_at or len(rules["groups"]) < 2:
            raise HTTPException(409, "只能整理未审核的多通式稿。")
        with store.connection() as db:
            decisions = decisions_for(db, revision)
            history = history_for(db, revision)
        protected = set(drawing_context(rules, decisions, history)["protected"])
        draft = deepcopy(rules)
        keep, remove = [], []
        for group in draft["groups"]:
            (keep if (group["name"] == body.group) == body.only else remove).append(group)
        if not keep or not remove:
            raise HTTPException(409, "请重新选择当前稿中的一张通式。")
        if any(not _eligible(g) or g.get("attachment") or g.get("partial_evidence") for g in remove):
            raise HTTPException(409, "移出项含组合限制、联动位置或独立定义，请先在原稿中处理。")
        affected = {k for g in remove for k in g["assignments"]}
        if affected.intersection(protected):
            raise HTTPException(409, "移出项含已锁定或受保护的分配，请先核对对应编号。")
        orphan = affected - {k for g in keep for k in g["assignments"]}
        rows = [r for r in records if r["id"] in orphan and not r["problems"]]
        # Only unique, independently verified assignments may be transferred.
        # Do not reinterpret lessons, deferred choices, or constrained formulas.
        hits = defaultdict(list)
        unresolved = set()
        unverified = defaultdict(list)
        for group in keep:
            if not _eligible(group) or group.get("attachment") or group.get("partial_evidence"):
                unresolved.update(orphan)
                continue
            trial = catalog(dict(formula=_formula(group), records=rows, history=history,
                                 protected=[], pins=group.get("pins"), expected_head=revision, check_cut_preference=True),
                            review_saved=True)
            for key, parts in trial["auto"].items():
                if key not in history:
                    hits[key].append((group, parts))
            unresolved.update(k for family in trial["families"] for k in family["ids"])
            for issue in trial["pending"]:
                if issue["code"] in UNRESOLVED_COMPETITOR:
                    unverified[issue["id"]].append((f"通式「{group['name']}」", issue))
                    unresolved.add(issue["id"])
        moved = {}
        for key, options in hits.items():
            if len(options) == 1 and key not in unresolved:
                group, parts = options[0]
                group["assignments"][key] = parts
                moved[key] = group["name"]
        names = [g["name"] for g in remove]
        draft.update(parent_id=revision, reason="整理通式，移出 " + "、".join(names)[:180],
                     groups=keep, scheme="unique" if len(keep)==1 else "grouped")
        result = calculate(records, draft, [], lambda _: None, alignment=edit_alignment(rules, draft, prior))
        if not set(moved) <= set(result["verified_ids"]):
            raise HTTPException(409, "移交的分子未能全部还原，请先核对对应通式。")
        impact = summarize_change(rules, draft, prior, result, len(records), force=True, records=records)
        owner = edits.commits.owner(project, revision, user, "changes")
        pending = {}
        for row in rows:
            key = row["id"]
            if key in unverified:
                pending[key] = dict(line=row["line"], disposition="unmatched", formula=None,
                                    **competitor_evidence(unverified[key]))
        preview = edits.commits.put(owner, source, "revision.workspace_organize", {
            "strict": dict(summary=impact, rules=draft, outcome=result, recovery={"pending": pending})})
        return {**preview, "pending": pending, "removed": names, "transferred": moved, "unassigned": sorted(orphan-set(moved)),
                "changes": workspace_recovery.destinations(records, rules, draft, affected)}

    @api.post(path+"/rename")
    def rename(project: str, revision: str, body: Rename, user=Depends(current)):
        source, rules, records, prior, _ = edits.snapshot(project, revision, user)
        if source.reviewed_at:
            raise HTTPException(409, "已审核版本不能修改变量名。")
        draft = deepcopy(rules)
        group = next((g for g in draft["groups"] if g["name"] == body.group), None)
        port = int(body.slot[1:])
        core = molecule(group["core"]) if group else None
        original = core_site_labels(core).get(port) if core else None
        if not original or original == body.label:
            raise InvalidInput("请选择当前通式的取代位并输入不同的新名称。")
        if body.label in occupied_names(group):
            suggestion = available_r(group)
            hint = f"新增独立位置时可在画布使用 {suggestion}。" if suggestion else ""
            positions = dict(name_positions(group))
            raise HTTPException(409, {
                "code": "rename_name_conflict",
                "message": f"通式「{body.group}」中已有变量 {body.label}，请换用其他名称。{hint}",
                "conflicts": [{"name": body.label, "previous": positions.get(body.label),
                               "proposed": positions.get(original), "original": original}],
            })
        if group.get("sub_definitions") or any(CHAIN_LENGTH_LABEL.fullmatch(s) for s in (body.label, original)):
            raise InvalidInput("本图带有嵌套定义或碳链限定，请在画布核对后调整。")
        if (not CUSTOM_VAR_LABEL.fullmatch(body.label)
                or (re.fullmatch(r"R\d+", body.label) and body.label != body.slot)):
            raise InvalidInput("请使用 Ra、L1、环A 等名称。重编号需在画布上调整对应端点。")
        node = next(a for a in core.GetAtoms() if not a.GetAtomicNum() and a.GetAtomMapNum() == port)
        node.SetProp("atomLabel", body.label)
        group["core"] = validated_formula_smiles(core, atom_variable_count(group))
        if core_site_labels(group["core"]).get(port) != body.label:
            raise ValueError("未能保留变量名称。")
        if group.get("attachment"):
            from markush.formulas.variable_attachment import rename_template
            rename_template(group,port,body.label)
        draft.update(parent_id=revision, reason=f"{group['name']} 变量 {original} 改名为 {body.label}")
        result = calculate(records, draft, [], lambda _: None, alignment=edit_alignment(rules, draft, prior))
        impact = summarize_change(rules, draft, prior, result, len(records), force=True, records=records)
        if impact["lost"] or impact["gained"] or impact["scope_lost"]:
            raise InvalidInput("改名后覆盖结果变化，请改用通式画布核对。")
        owner = edits.commits.owner(project, revision, user, "changes")
        preview = edits.commits.put(owner, source, "revision.workspace_rename", {
            "strict": dict(summary=impact, rules=draft, outcome=result)})
        return {**preview, "core": group["core"], "ids": list(group["assignments"]),
                "x_sites": atom_variable_count(group)}

    @api.post(path+"/word")
    def export_variables(project: str, revision: str, body: Selection, user=Depends(current)):
        snapshot = read(project, revision, user)
        data, fmt = variable_word(snapshot, body)
        with store.connection(write=True) as db:
            state = access(db, project, user)
            if (state["head_id"] != revision or
                    stereo_preference(db, project, state["batch_id"]) != snapshot["stereo_preference"]):
                raise HTTPException(409, "导出过程中当前稿已变化，请重新预览。")
            audit(db, project, user["id"], "workspace.variables.export", revision+" "+",".join(body.variables))
        return word_attachment(data, f"variables-{revision[:12]}", fmt)
