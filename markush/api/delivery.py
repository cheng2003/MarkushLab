"""Copy, review and export with live permission and version checks."""
from fastapi import Depends, HTTPException
from markush import contracts as c
from markush.exports.delivery import word_attachment
from markush.revisions.validation import clean_stage1
from markush.storage import saved_manuscript, audit, decode, encode, now, save_revision
from markush.claims.prior_art import evidence_signature, prior_documents, require_saved_exclusions, scope_blocked
from markush.api.formulas.schemes import complete_grouped_preview
from markush.claims.coverage import calculate
from markush.projects.access import access, scoped, evidence_rows, action_access, word_access
from markush.revisions.queries import (
    add_restore_sources, add_review_flags, revision_scheme, check_review_text, revision_comparison, review_note,
)


def _check_stage(db, project, user, stage):
    action = {1: "draft", 2: "layer_draft", 3: "prior_save"}.get(stage)
    if not action:
        raise HTTPException(409, "无法核对该版本的撰写阶段。")
    action_access(db, project, user, action)


def _citations(db, project, rules, *, historical=False):
    """Only print fields used by the draft, not unrelated guidance on the same page."""
    citations = []
    for kind in ("case", "support"):
        refs = evidence_rows(db, project, rules.get(f"{kind}_evidence_ids", []), kind,
                             allow_withdrawn=historical)
        for ref in refs:
            if ref.get("superseded"):
                if not historical:
                    raise HTTPException(409, "引用页已被替换，请重新核对后保存新版本。")
                ref = {"id": ref["id"], "title": "引用页已被替换", "label": "历史引用", "page": "—"}
            fields = ("id", "document_id", "kind", "title", "label", "page", "text_source")
            citations.append({key: ref[key] for key in fields if key in ref})
    return citations


def _checked_evidence(db, project, version, rules):
    """Historical citations remain readable. Writing requires the actual, active sources."""
    _citations(db, project, rules)
    if version["stage"] != 3:
        return []
    prior = prior_documents(db, project, rules.get("prior_document_ids", []))
    if not prior:
        raise HTTPException(409, "修订稿缺少现有技术材料，请重新对照。")
    snapshot = rules.get("prior_review", {}).get("evidence_signature")
    if not snapshot:
        # Older versions predate signatures. Use the original calculation's
        # material snapshot, never a fresh signature over an unverified copy.
        job = db.execute("""SELECT payload FROM jobs WHERE project_id=? AND target=? AND kind='coverage'""",
                         (project, version["id"])).fetchone()
        saved = decode(job["payload"]).get("prior") if job else None
        snapshot = evidence_signature(saved) if saved else None
    if snapshot != evidence_signature(prior):
        raise HTTPException(409, "指定材料的证据已更新或无法核实，请重新对照并保存新版本。")
    return prior


def _word_source(db, project, revision):
    """Capture the version, confirmation and references used by this ordinary draft."""
    row = dict(scoped(db, "revisions", project, revision))
    add_review_flags(db, project, [row])
    task = db.execute(
        """SELECT id,status,result,
           (SELECT generation FROM stage1_scope_progress WHERE revision_id=jobs.target) AS scope_generation
           FROM jobs WHERE kind='coverage' AND target=? AND project_id=?""", (revision, project)
    ).fetchone()
    refs, note, prior = [], "", None
    if row["stage"] >= 2:
        rules = decode(row["data"])
        refs = _citations(db, project, rules, historical=True)
        if row["stage"] == 3:
            note = review_note(db, project, row)
            prior = evidence_signature(prior_documents(db, project, rules["prior_document_ids"]))
    return row, task, refs, note, prior


def _write_copy(db, project, user, row, target, records, *, editable, keep_text):
    """Historical structure/alignment and optional current wording, all in one write transaction."""
    revision = target["id"]
    expected_head = row["head_id"]
    rules = decode(target["data"])
    previous_reason = (rules.get("reason") or "").strip()
    restore_note = f"从已确认版本 {revision[:8]} 建立修订稿" if editable else f"恢复至版本 {revision[:8]}"
    rules["reason"] = f"{restore_note}（原说明：{previous_reason}）"[:2000] if previous_reason else restore_note
    rules["batch_id"] = row["batch_id"]
    rules["parent_id"] = row["head_id"]
    rules["stage"] = target["stage"]
    alignment = None
    if target["stage"] == 1:
        rules["scheme"] = revision_scheme(rules)
        original = db.execute("""SELECT result,payload FROM jobs WHERE project_id=?
                                 AND target=? AND kind='coverage'""", (project, revision)).fetchone()
        if original:
            alignment = (decode(original["result"] or original["payload"]) or {}).get("alignment")
    prior = _checked_evidence(db, project, target, rules)
    if target["stage"] == 3 and rules.get("prior_review", {}).get("excluded_structures"):
        saved = db.execute(
            "SELECT result FROM jobs WHERE project_id=? AND target=? AND kind='coverage' AND status='done'",
            (project, revision),
        ).fetchone()
        require_saved_exclusions(rules, decode(saved["result"]) if saved and saved["result"] else {}, records)
    action = "revision.editable_copy" if editable else "revision.restore"
    result = save_revision(db, project, user["id"], rules, records, prior, action, alignment=alignment, disposition_source=revision)
    if not editable and target["stage"] == 1:
        # Parent stays the current head for history and lock checks. Even an empty
        # snapshot must stop text inheritance at the chosen historical version.
        text_version = expected_head if keep_text else revision
        serial, snapshot = saved_manuscript(db, project, row["batch_id"], text_version)
        db.execute("""INSERT INTO workspace_manuscripts(project_id,batch_id,revision_id,actor,created,edits)
                      VALUES(?,?,?,?,?,?)""", (project, row["batch_id"], result["revision_id"],
                                               user["id"], now(), encode(snapshot)))
        result["text_source"] = text_version
    if not editable:
        source = {**result, "restored_from": revision, "parent_id": expected_head, "batch_id": row["batch_id"]}
        if target["stage"] == 1:
            source["manuscript_serial"] = serial
        if target["stage"] == 3:
            original = dict(target)
            add_restore_sources(db, project, [original])
            source["prior_before_id"] = original["prior_before_id"]
        audit(db, project, user["id"], "revision.restore_source", encode(source))
    return result


def install_delivery(api, store, worker, current, assessments, working_copy, checked_draft_docx):
    @api.post("/api/projects/{project}/revisions/{revision}/restore", status_code=202)
    def restore_revision(project: str, revision: str, expected_head: str | None = None,
                         keep_text: bool = False, user=Depends(current)):
        return copy_revision(project, revision, expected_head, user, editable=False, keep_text=keep_text)

    @api.post("/api/projects/{project}/revisions/{revision}/editable-copy", status_code=202)
    def editable_copy(project: str, revision: str, user=Depends(current)):
        # The URL identifies the exact reviewed head shown at confirmation time.
        return copy_revision(project, revision, revision, user, editable=True)

    def copy_revision(project, revision, expected_head, user, *, editable, keep_text=False):
        with store.connection(write=True) as db:
            row = access(db, project, user)
            if not expected_head or row["head_id"] != expected_head:
                raise HTTPException(409, "当前草稿已更新，请刷新并重新确认要恢复的版本。")
            target = scoped(db, "revisions", project, revision)
            head = scoped(db, "revisions", project, expected_head)
            if target["batch_id"] != row["batch_id"] or head["batch_id"] != row["batch_id"]:
                raise HTTPException(409, "该历史版本属于之前的分子批次，无法直接恢复到当前批次。")
            if editable and (target["stage"] != 1 or not target["reviewed_at"]):
                raise HTTPException(409, "仅可从当前已确认的基础稿建立修订版。")
            if not editable and target["id"] == row["head_id"]:
                raise HTTPException(409, "当前已处于该版本，无需恢复。")
            # A restore (including undo/redo) replaces the shared head for everyone.
            for stage in dict.fromkeys((target["stage"], head["stage"])):
                _check_stage(db, project, user, stage)
            batch = scoped(db, "batches", project, row["batch_id"])
            records = decode(batch["records"])
            result = _write_copy(db, project, user, row, target, records, editable=editable, keep_text=keep_text)
        worker.wake.set()
        return result

    def review_source(db, project, revision, user):
        row = action_access(db, project, user, "review")
        version = scoped(db, "revisions", project, revision)
        _check_stage(db, project, user, version["stage"])
        if row["head_id"] != revision or row["batch_id"] != version["batch_id"]:
            raise HTTPException(409, "请确认当前版本。")
        if version["reviewed_at"]:
            raise HTTPException(409, "该版本已确认。")
        task = db.execute("""SELECT id,status,result,
                          (SELECT generation FROM stage1_scope_progress WHERE revision_id=jobs.target) AS scope_generation
                          FROM jobs WHERE project_id=? AND target=? AND kind='coverage'""",
                          (project, revision)).fetchone()
        if not task or task["status"] != "done" or not task["result"]:
            raise HTTPException(409, "等待核算完成。")
        records = scoped(db, "batches", project, version["batch_id"])["records"] if version["stage"] == 1 else None
        return version, task, records

    @api.post("/api/projects/{project}/revisions/{revision}/review")
    def review_revision(project: str, revision: str, body: c.Review, user=Depends(current)):
        with store.connection() as db:
            version, task, raw_records = review_source(db, project, revision, user)
        assessment = None
        acknowledged = False
        if version["stage"] == 1:
            with store.connection() as db:
                assessment = assessments.read(db, version, task, raw_records)
            if body.expected_result_digest and body.expected_result_digest != assessment.summary["current"]["result_digest"]:
                raise HTTPException(409, "核验依据已更新，请刷新后重新确认。")
            result = assessment.result
            if not clean_stage1(result):
                if not body.acknowledge_differences:
                    raise HTTPException(409, "基础版本存在覆盖差异、待确认项或成文待核对项。请核对差异，或勾选确认差异后继续。")
                acknowledged = True
        else:
            result = decode(task["result"])
        with store.connection(write=True) as db:
            # Re-check permissions and the exact snapshot after any expensive reassessment.
            if review_source(db, project, revision, user) != (version, task, raw_records):
                raise HTTPException(409, "草稿或核验结果已更新，请刷新后重新确认。")
            if assessment:
                if assessment.summary["reassessed"] and not body.expected_result_digest:
                    raise HTTPException(409, "旧版核验已重新计算，请先查看当前复评结果再确认。")
                if body.stereo_generation is not None:
                    from markush.substituents.review.handlers import stereo_preference
                    if stereo_preference(db, project, version["batch_id"])["generation"] != body.stereo_generation:
                        raise HTTPException(409, "本批构型提醒已变化，请重新打开确认窗口。")
                serial, manual = check_review_text(db, project, version, body)
                if manual:
                    acknowledged = True
                assessment.bind(db, version, task, acknowledged)
            if version["stage"] > 1 and scope_blocked(result):
                raise HTTPException(409, "请处理回拼、输入和有限条款范围问题后再确认。")
            if version["stage"] == 2 and result["missing_ids"]:
                raise HTTPException(409, "分层拓展的独立项整体需覆盖基础输入；排除结构请进入现有技术修订阶段。")
            rules = decode(version["data"])
            _checked_evidence(db, project, version, rules)
            if version["stage"] == 3:
                records = decode(scoped(db, "batches", project, version["batch_id"])["records"])
                require_saved_exclusions(rules, result, records)
                snapshot = rules.get("prior_review", {}).get("evidence_signature")
                if not snapshot:
                    if scope_blocked(calculate(records, rules, [], lambda _: None)):
                        raise HTTPException(409, "旧版本需重新核算并处理条款范围问题。")
            if version["stage"] == 3 and not body.note:
                raise HTTPException(400, "请记录该阶段的人工复核依据。")
            db.execute("UPDATE revisions SET reviewed_by=?,reviewed_at=? WHERE id=?", (user["id"], now(), revision))
            audit_note = body.note.strip()
            if assessment and manual:
                audit_note += f" [仅系统基础稿，未确认人工稿 {serial}]"
            if acknowledged:
                audit_note = (audit_note + " [已知悉差异并确认]").strip()
            audit(db, project, user["id"], "revision.review", revision + (" " + audit_note if audit_note else ""))
        return {"ok": True}

    @api.get("/api/projects/{project}/revisions/{revision}/word")
    def word(project: str, revision: str, chemdraw: bool = False, image_fallback: bool = False,
             grouped_preview: bool = False, system_only: bool = False, user=Depends(current)):
        with store.connection() as db:
            db.execute("BEGIN")
            p = dict(access(db, project, user))
            source = _word_source(db, project, revision)
            original, result, refs, note, _ = source
            # Preview flags and fragment projections must not mutate the signed version.
            row = original.copy()
            rules = decode(row["data"])
            serial, manual = saved_manuscript(db, project, row["batch_id"], revision) if row["stage"] == 1 else (0, {})
            if manual and not grouped_preview and not system_only:
                if p["head_id"] != revision:
                    raise HTTPException(409, "历史版含人工正文，请先恢复为新版本，或明确选择系统基础稿。")
                db.rollback()
                return working_copy(project, revision, user, chemdraw, image_fallback, serial)
            if (row["stage"] >= 2 or chemdraw) and (not result or result["status"] != "done"):
                raise HTTPException(409, "请等待草稿完成核算后再导出。")
            outcome = (decode(result["result"]) or {}) if result else {}
            if row["stage"] == 3 and rules.get("prior_review", {}).get("excluded_structures"):
                records = decode(scoped(db, "batches", project, row["batch_id"])["records"])
                require_saved_exclusions(rules, outcome, records)
            if row["stage"] == 1 and result and result["status"] == "done":
                raw_records = scoped(db, "batches", project, row["batch_id"])["records"]
                assessment = assessments.read(db, row, result, raw_records)
                outcome = assessment.result
                reviewed = assessment.summary["reviewed"]
                row["review_matches"] = bool(reviewed and reviewed["result_digest"] ==
                                             assessment.summary["current"]["result_digest"])
            if grouped_preview:
                if row["stage"] != 1 or not outcome.get("exact"):
                    raise HTTPException(409, "当前没有通过核对的完整分组通式。")
                records = scoped(db, "batches", project, row["batch_id"])["records"]
                preview = complete_grouped_preview(row["data"], records)
                if not preview:
                    raise HTTPException(409, "当前没有通过核对的完整分组通式。")
                rules, _, outcome = preview
                row.update(reviewed_at=None, review_matches=False)
            if row["stage"] == 1 and result and result["status"] == "done":
                from markush.chemistry import linked_r_layout, molecule
                from markush.substituents.review.handlers import bound_review, review_basis, workspace_fragments
                if any(linked_r_layout(molecule(g["core"])) or any(
                        t.count("*") > 1 for parts in g["assignments"].values() for t in parts)
                       for g in rules["groups"]):
                    basis = review_basis(db, project, revision, row, decode(raw_records), rules, outcome)
                    bound = bound_review(*basis)
                    row["fragment_selection"] = workspace_fragments.selection(bound, [], definition=True)
                    row["definition_columns"] = bound["variables"]
                    preference = bound["stereo_preference"]
            comparison = revision_comparison(db, project, row, outcome)
        data, word_format = checked_draft_docx(p, row, rules, outcome, refs, comparison=comparison, review_note=note,
                                               chemdraw=chemdraw, image_fallback=image_fallback)
        suffix = ("-grouped" if grouped_preview else "") + ("-chemdraw" if chemdraw and not image_fallback else "")
        attachment = word_attachment(data, f"markush-{revision[:12]}{suffix}"+("-system" if manual else ""), word_format)
        with store.connection(write=True) as db:
            current_project = word_access(db, project, user["id"], revision, refs)
            if _word_source(db, project, revision) != source or current_project["name"] != p["name"]:
                raise HTTPException(409, "导出时版本、确认记录或引用已变化，请重新核对后下载。")
            if "fragment_selection" in row:
                from markush.substituents.review.stereo import stereo_preference
                if (current_project["head_id"] != p["head_id"]
                        or saved_manuscript(db, project, row["batch_id"], revision)[0] != serial
                        or stereo_preference(db, project, row["batch_id"]) != preference):
                    raise HTTPException(409, "导出时稿件或构型设置已更新，请重新核对。")
            audit(db, project, user["id"], "revision.export", revision)
        return attachment
