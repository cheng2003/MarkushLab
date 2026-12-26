"""Submit and resolve suggestions against the same project, evidence and revision."""

from markush.chemistry import molecule
from markush.projects.access import access, action_access, evidence_rows, require_management, scoped, stable_read
from markush.storage import audit, decode, encode, now, uid
from .coverage import coverage_snapshot, independent_expanded, range_comparison
from .dispatch import scaffold_snapshot
from .review_policy import InvalidReview, ReviewConflict


def validate_layering_adoption(db, project, packet, opinion, applied):
    suggestion = decode(opinion["body"])
    if (suggestion.get("layering") or {}).get("review_gap"):
        raise ReviewConflict("请先补足建议中注明的复核依据。")
    refs = evidence_rows(db, project, suggestion["evidence_ids"])
    kinds = {item["kind"] for item in refs}
    if "case" not in kinds:
        raise InvalidReview("采纳分层意见需要引用参考案例。")
    rules = decode(applied["data"])
    # Only a successful trial writes this attribution into a structured draft.
    # A legacy opinion's applied_revision may have come from a status edit.
    if suggestion.get("layering") and (
        opinion["applied_revision"] != applied["id"]
        or (rules.get("layering_application") or {}).get("opinion_id") != opinion["id"]
        or applied["parent_id"] != packet["revision_id"]
    ):
        raise ReviewConflict("请在分层工作区核对试算结果并采纳此建议。")
    if applied["stage"] != 2 or suggestion["claim_id"] not in {claim["id"] for claim in rules["claims"]}:
        raise InvalidReview("请选择包含该条款的分层草稿版本。")
    descendant = db.execute(
        """
        WITH RECURSIVE lineage(id,parent_id) AS (
            SELECT id,parent_id FROM revisions WHERE project_id=? AND id=?
            UNION ALL SELECT r.id,r.parent_id FROM revisions r JOIN lineage l ON r.id=l.parent_id WHERE r.project_id=?
        )
        SELECT 1 FROM lineage WHERE id=?
    """,
        (project, applied["id"], project, packet["revision_id"]),
    ).fetchone()
    if not descendant:
        raise InvalidReview("应用版本须沿用意见所核对的草稿。")
    for item in refs:
        field = "case_evidence_ids" if item["kind"] == "case" else "support_evidence_ids"
        if item["id"] not in rules[field]:
            raise InvalidReview("应用版本需关联该意见引用的案例与本案依据。")
    result = db.execute(
        "SELECT status,result FROM jobs WHERE project_id=? AND kind='coverage' AND target=?",
        (project, applied["id"]),
    ).fetchone()
    if not result or result["status"] != "done":
        raise ReviewConflict("请等待应用版本重算后再记录采纳。")
    outcome = decode(result["result"])
    if (
        outcome["issues"]
        or outcome["pending"]
        or outcome["unassigned_ids"]
        or outcome.get("claim_blockers")
        or outcome["missing_ids"]
        or (outcome["scope"] == "finite" and (not outcome["complete"] or outcome["claim_issues"]))
    ):
        raise ReviewConflict("请先处理应用版本的回拼、覆盖或从属范围问题。")
    if "support" not in kinds:
        base = scoped(db, "revisions", project, packet["revision_id"])
        records = decode(scoped(db, "batches", project, base["batch_id"])["records"])
        before = coverage_snapshot(db, project, base, records)
        after = coverage_snapshot(db, project, applied, records)
        if not before or not before["complete"] or not after or not after["complete"]:
            raise ReviewConflict("请核算完整范围，或补充本案依据后再采纳。")
        changes = range_comparison(before, after, records)
        if independent_expanded(after, changes):
            raise InvalidReview("扩大独立项范围时请关联本案依据。")


def opinions(store, project, body, user, *, dispatch=None):
    with store.connection(write=True) as db:
        if dispatch is not None:
            dispatch.validate(db)
        current_project = access(db, project, user)
        source = scoped(db, "packets", project, body.packet_id)
        if source["task"] == "layering":
            action_access(db, project, user, "layer_draft")
        if source["task"] == "upper_layering":
            raise ReviewConflict("上位分层记录由工作台自动生成。")
        batch_scaffold = dispatch is not None and source["task"] == "scaffold" and source["revision_id"] is None
        if (
            body.source in {"deepseek", "workbuddy_api", "workbuddy_sdk"}
            and not batch_scaffold
            and source["revision_id"] != current_project["head_id"]
        ):
            raise ReviewConflict("草稿已更新，请对当前版本重新生成建议。")
        payload = decode(source["body"])
        if source["task"] == "scaffold" and (
            payload.get("batch_id") != current_project["batch_id"]
            or (source["revision_id"] and source["revision_id"] != current_project["head_id"])
            or payload.get("scaffold_snapshot") != scaffold_snapshot(db, project, current_project)
        ):
            raise ReviewConflict("分子批次、稿件或骨架候选已变化，请重新生成证据包。")
        available = {item["id"] for item in payload["evidence"]}
        evidence_rows(db, project, available)
        claims = {item["id"] for item in payload["claims"]}
        compounds = set(payload["compound_ids"])
        candidates = {item["id"] for item in payload["candidates"]}
        ids = []
        for item in body.suggestions:
            refs = set(item.evidence_ids)
            if refs - available or (source["task"] == "prior_art" and not refs):
                raise InvalidReview("意见引用必须来自本证据包。")
            if item.layering and source["task"] != "layering":
                raise InvalidReview("组合改动仅适用于分层建议。")
            if item.layering and any(set(layer.evidence_ids) - refs for layer in item.layering.layers):
                raise InvalidReview("从属层引用必须来自本条建议的证据。")
            if (
                item.layering
                and body.source != "program"
                and source["task"] == "layering"
                and any(not layer.evidence_ids for layer in item.layering.layers)
            ):
                raise InvalidReview("分层建议的每条从属层须引用证据页。")
            if (
                (item.claim_id and item.claim_id not in claims)
                or (item.compound_id and item.compound_id not in compounds)
                or (item.candidate_id and item.candidate_id not in candidates)
            ):
                raise InvalidReview("意见中的条款、分子或候选定位无效。")
            if source["task"] == "prior_art" and not item.claim_id:
                raise InvalidReview("现有技术意见必须定位到一项草稿条款。")
            if source["task"] == "scaffold" and not (item.candidate_id or item.alternative_core):
                raise InvalidReview("骨架意见必须指定候选编号或备选通式。")
            if item.alternative_core and (
                source["task"] != "scaffold" or not molecule(item.alternative_core)
            ):
                raise InvalidReview("备选骨架无法解析或不适用于本任务。")
            identifier = uid()
            db.execute(
                """INSERT INTO opinions(id,project_id,packet_id,revision_id,body,source,status,created)
                          VALUES(?,?,?,?,?,?,'open',?)""",
                (
                    identifier,
                    project,
                    body.packet_id,
                    source["revision_id"],
                    encode(item.model_dump()),
                    body.source,
                    now(),
                ),
            )
            audit(db, project, user["id"], "opinion.submit", identifier)
            ids.append(identifier)
    return {"ids": ids}


def resolve_opinion(store, project, opinion, body, user):
    with store.connection(write=True) as db:
        head = access(db, project, user)
        row = scoped(db, "opinions", project, opinion)
        packet_row = scoped(db, "packets", project, row["packet_id"])
        if packet_row["task"] == "layering":
            action_access(db, project, user, "layer_apply")
        if packet_row["task"] == "upper_layering":
            raise ReviewConflict("上位取代基草稿可直接导出 Word。")
        # Reopening or dismissing an opinion also withdraws its published
        # guidance. Rebinding the applied revision changes its provenance.
        guidance = db.execute(
            "SELECT revision_id FROM case_guidance WHERE opinion_id=? AND withdrawn=0", (opinion,)
        ).fetchone()
        if guidance:
            require_management(head)
            if body.status == "accepted" and body.applied_revision_id and body.applied_revision_id != guidance["revision_id"]:
                raise ReviewConflict("请先撤回已发布的通用指导，再更换应用版本。")
        if body.status == "accepted" and not body.applied_revision_id:
            raise InvalidReview("请关联已体现修改的草稿版本。")
        applied_id = body.applied_revision_id
        if applied_id:
            applied = scoped(db, "revisions", project, body.applied_revision_id)
            batch_id = decode(packet_row["body"])["batch_id"]
            if applied["batch_id"] != batch_id or applied["id"] == row["revision_id"]:
                raise InvalidReview("请关联同一批次的新草稿版本。")
            if packet_row["task"] == "layering":
                if body.status == "accepted":
                    validate_layering_adoption(db, project, packet_row, row, applied)
        if body.status != "accepted":
            if packet_row["task"] == "layering" and decode(row["body"]).get("layering"):
                # A status change neither assigns a different trial nor erases the
                # successful trial needed to accept the same draft again.
                applied_id = row["applied_revision"]
            db.execute("UPDATE case_guidance SET withdrawn=1 WHERE opinion_id=? AND withdrawn=0", (opinion,))
        db.execute(
            "UPDATE opinions SET status=?,resolution=?,resolved_by=?,applied_revision=? WHERE id=?",
            (body.status, body.reason, user["id"], applied_id, opinion),
        )
        audit(db, project, user["id"], "opinion." + body.status, opinion)
    return {"ok": True}


def publish_guidance(store, project, opinion, body, user):
    with store.connection(write=True) as db:
        action_access(db, project, user, "layer_guidance")
        row = scoped(db, "opinions", project, opinion)
        packet = scoped(db, "packets", project, row["packet_id"])
        if row["status"] != "accepted" or packet["task"] != "layering" or not row["applied_revision"]:
            raise ReviewConflict("可发布已采纳的分层意见。")
        applied = scoped(db, "revisions", project, row["applied_revision"])
        if not applied["reviewed_at"]:
            raise ReviewConflict("请先确认应用版本。")
        validate_layering_adoption(db, project, packet, row, applied)
        if body.evidence_id not in decode(row["body"])["evidence_ids"]:
            raise InvalidReview("请选择该意见引用的共享案例证据。")
        evidence = evidence_rows(db, project, [body.evidence_id], "case")[0]
        shared = db.execute("SELECT shared FROM documents WHERE id=?", (evidence["document_id"],)).fetchone()
        if not shared["shared"]:
            raise ReviewConflict("请先由案例所属项目负责人或系统管理员共享该案例。")
        if db.execute(
            "SELECT 1 FROM case_guidance WHERE opinion_id=? AND withdrawn=0", (opinion,)
        ).fetchone():
            raise ReviewConflict("此意见已有已发布的通用指导。")
        identifier = uid()
        db.execute(
            """INSERT INTO case_guidance(id,evidence_id,opinion_id,revision_id,author,text,created)
                      VALUES(?,?,?,?,?,?,?)""",
            (identifier, body.evidence_id, opinion, row["applied_revision"], user["id"], body.text, now()),
        )
        audit(db, project, user["id"], "guidance.publish", identifier)
    return {"id": identifier}


def withdraw_guidance(store, project, opinion, user):
    with store.connection(write=True) as db:
        action_access(db, project, user, "manage")
        scoped(db, "opinions", project, opinion)
        row = db.execute(
            "SELECT id FROM case_guidance WHERE opinion_id=? AND withdrawn=0", (opinion,)
        ).fetchone()
        if row:
            db.execute("UPDATE case_guidance SET withdrawn=1 WHERE id=?", (row["id"],))
            audit(db, project, user["id"], "guidance.withdraw", row["id"])
    return {"ok": True}


def audit_events(store, project, user):
    def read(db):
        action_access(db, project, user, "manage")
        return [
            dict(row)
            for row in db.execute(
                """SELECT a.*,u.username FROM audit a LEFT JOIN users u ON u.id=a.user_id
               WHERE a.project_id=? ORDER BY a.id DESC LIMIT 120""",
                (project,),
            )
        ]

    return stable_read(store, read)
