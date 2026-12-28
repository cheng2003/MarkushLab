"""Revision edits, fragments, decisions and scope changes."""
from markush.errors import InvalidInput
from contextlib import nullcontext
from copy import deepcopy

from fastapi import APIRouter, Depends, HTTPException

from markush import contracts as c
from markush.infrastructure import ai_preview
from markush.formulas.core_edit import plan_edit, prepare_form_changes
from markush.claims import scope_progress
from markush.chemistry import draft_attachment_atoms, molecule, validate_draft_structure
from markush.claims.outline import stage1_draft
from markush.claims.body import stage1_claim_body
from markush.chem.sites import draft_smiles_molecule, read_molfile_with_custom_labels, serialize_draft_mol
from markush.formulas.names import available_r, variable_locations
from markush.substituents.fragments.split import (
    preview_fragment_split, prune_group_sub_definitions, replace_sub_definition_structure,
)
from markush.substituents.fragments.tree import propose_tree
from markush.revisions.changes import edit_alignment, normalize_evidence, summarize_change
from markush.revisions.commit import Source, completed_coverage, fingerprint
from markush.revisions.lineage import trace_sources
from markush.revisions.mutations import term_key
from markush.storage import audit, decode, encode
from markush.claims.upper_layering import option_values
from markush.revisions.validation import clean_stage1, stage1_preview, limit_paragraphs
from markush.claims.coverage import calculate
from markush.projects.access import access, scoped, evidence_rows
from markush.revisions.queries import revision_scheme
from .schemes import editable_figure_rules
from .previews import preview_user


def check_fragment_names(group, body):
    """Only additional outlets declare new names. The return bond keeps its original port."""
    before = draft_attachment_atoms(molecule(body.original))
    # Inspect aliases before attachment validation. An unnumbered custom label
    # on a new branch would otherwise be reported as a missing port number.
    raw = (read_molfile_with_custom_labels(body.replacement) if body.format == "molfile"
           else draft_smiles_molecule(body.replacement))
    if not raw:
        return
    ports = {atom.GetAtomMapNum() for atom in raw.GetAtoms() if not atom.GetAtomicNum()}
    # Missing or changed return bonds are handled by the structural validator.
    if not before.keys() < ports:
        return
    drawn = serialize_draft_mol(raw)
    occupied = dict(variable_locations(group))
    displayed = molecule(drawn)
    extra = [(name, pos) for name, pos in variable_locations({"core": drawn})
             if displayed.GetAtomWithIdx(pos["atom"]).GetAtomMapNum() not in before]
    conflicts = [{"name": name, "previous": occupied[name], "proposed": pos}
                 for name, pos in extra if name in occupied]
    if conflicts:
        labels = "、".join(c["name"] for c in conflicts)
        suggestion = available_r(group, [name for name, _ in extra])
        hint = f"独立变量可在通式画布使用 {suggestion}。" if suggestion else ""
        if body.linked_site is not None or body.split_id or len(before) != 1:
            hint += "编辑此片段时请保留原有连接端，不可新增连接端。"
        else:
            hint += "如需新增子变量，请切换到下一级拆分。"
        raise HTTPException(409, {"code": "fragment_name_conflict", "conflicts": conflicts,
                                  "message": f"通式「{group['name']}」已使用 {labels}。{hint}"})


def update_group_fragment_references(group, claims, replacements):
    by_key = {}
    for original, replacement in replacements.items():
        if term_key(by_key.setdefault(term_key(original), replacement)) != term_key(replacement):
            raise InvalidInput("同一片段存在多种修改结果，请核对后再保存。")
    found = False

    def replace(combo):
        nonlocal found
        result = []
        for part in combo:
            key = term_key(part)
            if key in by_key:
                found = True
                part = by_key[key]
            result.append(part)
        return result

    group["assignments"] = {identifier: replace(combo) for identifier, combo in group["assignments"].items()}
    if group["combinations"] is not None:
        group["combinations"] = [replace(combo) for combo in group["combinations"]]
    for claim in claims:
        combinations = claim.get("combinations", {})
        if group["name"] in combinations:
            combinations[group["name"]] = [replace(combo) for combo in combinations[group["name"]]]
    if found:
        prune_group_sub_definitions(group)
    return found


class Stage1Edits:
    """Capture a consistent edit source and submit only the recomputed server plan."""

    def __init__(self, store, assessments, commits):
        self.store = store
        self.assessments = assessments
        self.commits = commits

    def snapshot(self, project, revision, user, total_job=None, assisted=False, *, form=None, editing_group=None,
                 connection=None):
        # A drawing also reads decisions and a job in the caller's transaction.
        with (nullcontext(connection) if connection is not None else self.store.connection()) as db:
            if connection is None:
                db.execute("BEGIN")
            rules, records = editable_figure_rules(db, project, revision, user, total_job, assisted)
            row = scoped(db, "revisions", project, revision)
            if form is not None:
                if form["batch_id"] != row["batch_id"]:
                    raise HTTPException(409, "批次或草稿已更新，请刷新后再保存。")
                if form["prior_document_ids"]:
                    raise HTTPException(400, "现有技术材料在第三阶段绑定。")
                evidence_rows(db, project, form["case_evidence_ids"], "case")
                evidence_rows(db, project, form["support_evidence_ids"], "support")
            total = scoped(db, "jobs", project, total_job) if total_job is not None else None
            job = completed_coverage(db, project, revision)
            source = Source.capture(row, records, job, total=total, assisted=assisted)
            if total is not None:
                baseline = None
            else:
                raw = scoped(db, "batches", project, row["batch_id"])["records"]
                baseline = self.assessments.read(db, row, job, raw).result
            history = None
            if total_job is None and (editing_group or form):
                names = {editing_group} if editing_group else set()
                if form:
                    parents = {g["name"]:g["core"] for g in rules["groups"]}
                    names.update(g["name"] for g in form["groups"] if parents.get(g["name"]) != g["core"])
                verified = set(baseline["verified_ids"])
                pending = {g["name"] for g in rules["groups"] if g["assignments"].keys() - verified}
                history = trace_sources(db, row, rules, names & pending)
        if baseline is None:
            baseline = calculate(records, rules, [], lambda _: None, alignment=decode(total["result"]).get("alignment"))
        return source, rules, records, baseline, history

    def submit(self, project, revision, user, source, action, previous, draft, records, prior,
                    *, pending=(), outcome=None, ai_result=None, migration=None, force_confirmation=False):
        normalize_evidence(draft)
        if outcome is None:
            alignment = edit_alignment(previous, draft, prior)
            outcome = calculate(records, draft, [], lambda _: None, alignment=alignment)
        summary = summarize_change(previous, draft, prior, outcome, len(records), pending=pending, force=force_confirmation,
                                   migration=migration, records=records)
        plan = {"summary": summary, "rules": draft, "outcome": outcome}
        return self.commits.submit(project, revision, user, source, action, plan, ai_result=ai_result)

    def save_form(self, project, revision, draft, user):
        source, previous, records, prior, history = self.snapshot(project, revision, user, form=draft)
        if draft.get("scheme") is None:
            draft["scheme"] = revision_scheme(previous)
        pending, migration = prepare_form_changes(previous, draft, records, history, prior)
        return self.submit(project, revision, user, source, "revision.save", previous, draft,
                           records, prior, pending=pending, migration=migration)


def edit_router(edits, current):
    api = APIRouter()
    store, assessments, commits = edits.store, edits.assessments, edits.commits

    @api.post("/api/projects/{project}/previews/discard")
    def discard_preview(project: str, body: c.PreviewTicket, user=Depends(current)):
        with store.connection() as db:
            access(db, project, user)
        commits.discard(project, user["id"], body.preview_id)
        return {"ok": True}

    @api.post("/api/projects/{project}/revisions/{revision}/scope/continue")
    def continue_scope(project: str, revision: str, body: c.ScopeContinuation, user=Depends(current)):
        def snapshot(db):
            project_row = access(db,project,user)
            row = scoped(db,"revisions",project,revision)
            if (row["stage"]!=1 or row["reviewed_at"] or project_row["head_id"]!=revision
                    or project_row["batch_id"]!=row["batch_id"]):
                raise HTTPException(409,"请在当前未审核的第一步稿件上继续核算。")
            job = completed_coverage(db,project,revision)
            records = scoped(db,"batches",project,row["batch_id"])["records"]
            return row,job,records

        with store.connection() as db:
            row, job, raw = snapshot(db)
            current_assessment = assessments.read(db,row,job,raw)
            if body.expected_result_digest!=current_assessment.summary["current"]["result_digest"]:
                raise HTTPException(409,"核验进度已更新，请刷新后继续。")
            evidence = scope_progress.load(db,revision,current_assessment)
        epoch,result,blob = scope_progress.advance(current_assessment,decode(row["data"]),decode(raw),evidence)
        with store.connection(write=True) as db:
            if snapshot(db)!=(row,job,raw):
                raise HTTPException(409,"另一窗口已核算或更新了稿件，未覆盖其结果。")
            scope_progress.persist(db,revision,current_assessment.key,epoch,result,blob)
            audit(db,project,user["id"],"revision.scope",revision)
        scope = current_assessment.result["draft_scope"]
        return dict(result_digest=fingerprint(encode([current_assessment.key,fingerprint(result)])),
                    resumable=scope_progress.can_resume(scope), complete=scope["complete"],
                    checked=scope["checked_combinations"], extras=scope["extra_count"],
                    progress=scope["continuation"], stop_reasons=scope["stop_reasons"])

    def calculate_limits(project, revision, enable, user):
        source, previous, records, prior, _ = edits.snapshot(project, revision, user)
        if source.reviewed_at:
            raise HTTPException(409, "该版本已审核，请先核对当前稿。")
        rules = deepcopy(previous)
        alignment = prior.get("alignment")
        rules.update(write_combination_limits=enable, parent_id=revision,
                     reason="写入关联限定" if enable else "取消关联限定")
        normalize_evidence(rules)
        outcome = calculate(records, rules, [], lambda _: None, alignment=alignment)
        return source, previous, rules, records, prior, outcome

    @api.get("/api/projects/{project}/revisions/{revision}/combination-limits")
    def preview_limits(project: str, revision: str, enable: bool, user=Depends(current)):
        source, previous, rules, records, prior, outcome = calculate_limits(project, revision, enable, user)
        draft = stage1_preview(rules)
        paragraphs = limit_paragraphs(draft)
        summary = summarize_change(previous, rules, prior, outcome, len(records))
        preview_id = None
        if not enable or outcome["draft_scope"]["limited_groups"]:
            owner = commits.owner(project, revision, user, "changes")
            plan = {"summary": summary, "rules": rules, "outcome": outcome}
            preview_id = commits.put(owner, source, "revision.limits", {"strict":plan})["preview_id"]
        return {"draft_scope": outcome["draft_scope"], "status": outcome["validation"]["status"],
                "paragraphs": paragraphs, "issues": draft["text_audit"]["issues"],
                "preview_id": preview_id, "risks": summary["risks"]}

    @api.post("/api/projects/{project}/revisions/{revision}/combination-limits", status_code=202)
    def save_limits(project: str, revision: str, enable: bool, user=Depends(current)):
        source, previous, rules, records, prior, outcome = calculate_limits(project, revision, enable, user)
        if enable and not outcome["draft_scope"]["limited_groups"]:
            raise HTTPException(409, "未能生成可核对的关联限定，请先核对变量和片段。")
        return edits.submit(project, revision, user, source, "revision.limits", previous, rules, records, prior,
                           outcome=outcome)

    @api.post("/api/projects/{project}/revisions/{revision}/fragment", status_code=202)
    def replace_fragment(project: str, revision: str, body: c.FragmentEdit, total_job: str | None = None,
                         assisted: bool = False, confirm_impact: bool = False, user=Depends(current)):
        source, previous, records, prior, _ = edits.snapshot(project, revision, user, total_job, assisted)
        rules = deepcopy(previous)
        claim_body = stage1_claim_body(rules, stage1_draft(rules))
        known_smiles = {item["smiles"] for item in claim_body["fragments"]}
        for block in claim_body["body"]:
            for entry in (block.get("text_fragments") or {}).values():
                known_smiles.add(entry["smiles"])
        original_key = term_key(body.original)
        if not any(original_key == term_key(s) for s in known_smiles):
            raise HTTPException(404, "当前基础草稿未引用该片段。")
        groups = [group for group in rules["groups"] if not body.group or group["name"] == body.group]
        if not body.group:
            groups = [g for g in groups if any(
                any(term_key(part) == original_key for part in combo) for combo in (
                    *g["assignments"].values(), *(g.get("combinations") or ()),
                    *(parts for c in rules["claims"] for parts in c["combinations"].get(g["name"], ()))
                )
            )]
            if len(groups) > 1:
                raise HTTPException(409, "多个通式引用这个片段，请指定要修改的通式。")
        for group in groups:
            check_fragment_names(group, body)
        replacement = validate_draft_structure(body.original, body.replacement, replacement_format=body.format)
        if body.linked_site is not None or body.split_id:
            before = draft_attachment_atoms(molecule(body.original))
            after = draft_attachment_atoms(molecule(replacement))
            if before.keys() != after.keys() or any(atom.GetDegree() != 1 for atom in after.values()):
                raise InvalidInput("请保留全部原有连接端点及编号，每个端点只接一条键。")
            if body.split_id and any(before[port].GetBonds()[0].GetBondType() != atom.GetBonds()[0].GetBondType()
                                     for port, atom in after.items()):
                raise InvalidInput("请保留所有子变量连接端点原有的键型。")
        found = False
        for group in groups:
            if body.split_id:
                definition = next((item for item in group.get("sub_definitions", [])
                                   if item.get("id") == body.split_id and item.get("source") == "manual"), None)
                if not definition or (body.original != definition["figure"] and
                                      not any(value and term_key(value) == original_key
                                              for option in definition["options"] for value in option_values(option))):
                    raise HTTPException(404, "当前通式的子 R 位定义未引用该片段。")
                replacements = replace_sub_definition_structure(group, definition, body.original, replacement)
            elif body.linked_site is not None:
                prefix = f"R{body.linked_site}="
                updated = prefix + replacement
                if len(updated) > 4000:
                    raise InvalidInput("修改后的相连变量片段超出 SMILES 长度限制。")
                replacements = {prefix + body.original: updated}
            else:
                replacements = {body.original: replacement}
            found = update_group_fragment_references(group, rules["claims"], replacements) or found
        if not found:
            raise HTTPException(404, "当前编辑位置未引用该片段。")
        rules.update(parent_id=revision, reason="修改总通式备选的片段结构" if total_job else "修改基础稿片段结构")
        return edits.submit(project, revision, user, source, "revision.fragment_edit", previous, rules, records, prior,
                            force_confirmation=confirm_impact)

    @api.post("/api/projects/{project}/revisions/{revision}/fragment-split/tree")
    def preview_tree(project: str, revision: str, body: c.FragmentTreePreview, total_job: str | None = None,
                     assisted: bool = False, user=Depends(preview_user(current))):
        source, previous, records, prior, _ = edits.snapshot(project, revision, user, total_job, assisted)
        rules, report = propose_tree(previous, body.original, body.group, body.parent_id)
        rules.update(parent_id=revision, reason="按实际配对分层拆分取代基，保留未归纳的具体取值。")
        # A locally unique branch may project to different places on the
        # original molecule. Keep only a fully revalidated prefix of the tree.
        normalize_evidence(rules)
        group = next(g for g in rules["groups"] if g["name"] == report["group"])
        ai_preview.set_stage("verifying")
        rejected = 0
        while report["layers"]:
            ai_preview.checkpoint()
            alignment = edit_alignment(previous, rules, prior)
            outcome = calculate(records, rules, [], lambda *_: None, alignment=alignment)
            clean = clean_stage1(outcome) and stage1_preview(rules)["text_audit"]["ok"]
            if clean:
                break
            issues = outcome["validation"]["issues"]
            if not any(i["code"].startswith("mapping_sub") for i in issues):
                break
            rejected += 1
            report["layers"].pop()
            group["sub_definitions"].pop()
        if not report["layers"]:
            raise HTTPException(400, "子变量在原分子上的位置不唯一，已保留原稿。请手动指定切口。")
        report["rejected"] = rejected
        summary = summarize_change(previous, rules, prior, outcome, len(records), records=records)
        if not clean:
            return {**report, "strict":summary, "blocked":"整稿位置、取值或成文范围仍需核对，未开放自动保存。"}
        owner = commits.owner(project, revision, user, "changes")
        ai_preview.checkpoint()
        plan = {"summary": summary, "rules": rules, "outcome": outcome}
        ticket = commits.put(owner, source, "revision.fragment_tree", {"strict":plan})
        return {**report, **ticket}

    @api.post("/api/projects/{project}/revisions/{revision}/fragment-split/preview")
    def preview_split_fragment(project: str, revision: str, body: c.FragmentSplitEdit, total_job: str | None = None,
                               assisted: bool = False, user=Depends(current)):
        with store.connection() as db:
            rules, _ = editable_figure_rules(db, project, revision, user, total_job, assisted)
        return preview_fragment_split(
            rules, body.original, body.template,
            replacement_format=body.format, group_name=body.group, display_mode=body.display_mode,
            parent_id=body.parent_id, suggest_names=body.suggest_names,
        )

    @api.post("/api/projects/{project}/revisions/{revision}/fragment-split", status_code=202)
    def apply_split_fragment(project: str, revision: str, body: c.FragmentSplitEdit, total_job: str | None = None,
                             assisted: bool = False, user=Depends(current)):
        source, previous, records, prior, _ = edits.snapshot(project, revision, user, total_job, assisted)
        rules = deepcopy(previous)
        preview = preview_fragment_split(
            rules, body.original, body.template,
            replacement_format=body.format, group_name=body.group, display_mode=body.display_mode,
            parent_id=body.parent_id, suggest_names=body.suggest_names,
        )
        # Recompute on this revision and template. A generic impact confirmation
        # cannot grant permission to reinterpret a reused variable name.
        conflicts = preview["name_conflicts"]
        expected = {c["name"]: c["suggestion"] for c in conflicts}
        if expected != body.confirmed_names:
            if not expected:
                raise HTTPException(409, "变量已变化，请重新预览拆分。")
            raise HTTPException(409, {"code": "split_name_conflict", "conflicts": conflicts,
                                      "message": "通式已有同名变量，请确认下一级名称。"})
        target = next((item for item in rules["groups"] if item["name"] == preview["group"]), None)
        if target is None:
            raise HTTPException(404, "当前基础草稿未找到对应的通式系列。")
        target.setdefault("sub_definitions", []).append(preview["definition"])
        label = "、".join(preview["variables"])
        rules.update(
            parent_id=revision,
            reason=f"将 {preview['site_label']} 片段拆分为子变量 {label}",
        )
        return edits.submit(project, revision, user, source, "revision.fragment_split", previous, rules, records, prior)

    @api.post("/api/projects/{project}/revisions/{revision}/fragment-split/remove", status_code=202)
    def remove_split_fragment(project: str, revision: str, body: c.FragmentSplitRemove, user=Depends(current)):
        source, previous, records, prior, _ = edits.snapshot(project, revision, user)
        rules = deepcopy(previous)
        target = next((item for item in rules["groups"] if item["name"] == body.group), None)
        if target is None:
            raise HTTPException(404, "当前基础草稿未找到对应的通式系列。")
        existing = target.get("sub_definitions", [])
        updated = [item for item in existing if item.get("id") != body.split_id]
        if len(updated) == len(existing):
            raise HTTPException(404, "未找到要撤销的子 R 位拆分。")
        target["sub_definitions"] = updated
        prune_group_sub_definitions(target)
        rules.update(parent_id=revision, reason="撤销片段子 R 位拆分")
        return edits.submit(project, revision, user, source, "revision.fragment_split_remove", previous, rules, records, prior)

    @api.post("/api/projects/{project}/revisions/{revision}/changes/apply", status_code=202)
    def apply_changes(project: str, revision: str, body: c.CoreApply, user=Depends(current)):
        owner = commits.owner(project, revision, user, "changes")
        return commits.commit(owner, user, body.preview_id, body.choice, body.confirmed, allow_external=body.allow_external)

    @api.post("/api/projects/{project}/revisions/{revision}/assignment-decisions", status_code=202)
    def save_decisions(project: str, revision: str, body: c.AssignmentDecision, user=Depends(current)):
        source, previous, records, prior, _ = edits.snapshot(project, revision, user)
        if source.reviewed_at:
            raise HTTPException(409, "已审核版本不能直接更改归属决定。")
        label = {"lock":"锁定当前归属", "reject_history":"不复用历史归属", "clear":"撤销归属决定"}[body.action]
        rules = {**previous, "parent_id":revision, "reason":f"{label}（{len(body.lines)} 条）"}
        plan = {"rules":rules, "outcome":prior, "decision_change":body,
                "summary":{"requires_confirmation":False}}
        return commits.submit(project, revision, user, source, "assignment."+body.action, plan)

    def prepare_edit(project, revision, body, total_job, assisted, user):
        source, rules, records, prior, history = edits.snapshot(project, revision, user, total_job, assisted,
                                                               editing_group=body.group)
        if not any(g["name"] == body.group for g in rules["groups"]):
            raise HTTPException(404, "当前基础草稿未引用该结构。")
        plans = plan_edit(rules, records, body, history, prior=prior)
        for key, plan in plans.items():
            reason = "修改总通式备选的结构" if total_job else "修改基础稿结构"
            if body.retry_saved:
                reason = "重算已保存的母核与取值"
            if key == "alternative":
                reason += f"（确认新增 R{plan['summary']['port']} 接回原片段）"
            elif key == "include_unassigned":
                reason += f"（补入 {len(plan['summary']['include_ids'])} 条未归组分子）"
            if key != "alternative" and body.position_strategy:
                selected = next(s for s in plans["strict"]["summary"]["position_choices"]
                                if s["id"] == body.position_strategy)
                reason += "，确认" + selected["title"]
            plan["rules"].update(parent_id=revision, reason=reason)
        owner = commits.owner(project, revision, user, "core", total_job, assisted)
        return commits.put(owner, source, "revision.core_edit", plans)

    @api.post("/api/projects/{project}/revisions/{revision}/core/preview")
    def preview_core(project: str, revision: str, body: c.CoreEdit, total_job: str | None = None,
                     assisted: bool = False, user=Depends(current)):
        return prepare_edit(project, revision, body, total_job, assisted, user)

    @api.post("/api/projects/{project}/revisions/{revision}/core/apply", status_code=202)
    def apply_core(project: str, revision: str, body: c.CoreApply, total_job: str | None = None,
                   assisted: bool = False, user=Depends(current)):
        owner = commits.owner(project, revision, user, "core", total_job, assisted)
        return commits.commit(owner, user, body.preview_id, body.choice, body.confirmed, allow_external=body.allow_external)

    @api.post("/api/projects/{project}/revisions/{revision}/core", status_code=202)
    def replace_core(project: str, revision: str, body: c.CoreEdit, total_job: str | None = None,
                     assisted: bool = False, user=Depends(current)):
        preview = prepare_edit(project, revision, body, total_job, assisted, user)
        if preview["strict"]["requires_confirmation"]:
            raise HTTPException(409, detail=preview)
        action = c.CoreApply(preview_id=preview["preview_id"], choice="strict")
        return apply_core(project, revision, action, total_job, assisted, user)

    return api
