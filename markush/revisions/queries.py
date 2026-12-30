"""Read models, historical scheme recognition and review preconditions."""
from functools import lru_cache
from fastapi import HTTPException
from markush.agents import scaffold_assist as stage1_assist
from markush.claims import scope_progress
from markush.claims.outline import structure_references
from .validation import (
    RENDER_VERSION, VERSION as VALIDATION_VERSION, current_validation, stage1_preview,
)
from markush.storage import saved_manuscript, LOCAL_PREVIEW_USER, decode
from markush.claims.coverage import coverage_snapshot, range_comparison
from markush.projects.access import scoped


def job_view(row, full=True, *, db=None):
    result = decode(row["result"]) if full else None
    draft = {}
    if db is not None and row["kind"] == "scaffolds":
        from markush.jobs.drafts import pending
        draft = pending(db, row)
    if result and row["kind"] == "stage1_draw":
        # Per-source atom maps are available on the job's drawing-fragments route.
        result.pop("_fragment_index", None)
        from markush.substituents.skeletal import trial_labels
        if display := trial_labels(result):
            result["display_text"] = display
    if result and row["kind"] == "scaffolds":
        result.get("shelf", {}).pop("_search", None)
    if result and row["kind"] in ("total_formula", stage1_assist.JOB_KIND):
        from markush.formulas.design import public_result
        result = public_result(result)
    return {**{key: row[key] for key in ("id", "kind", "status", "target", "progress", "error", "created")},
            "timing": {key: value for key, value in (decode(row["timing"]) or {}).items() if key != "workload"} or None,
            "result": result, **draft}


def _formula_job_view(job):
    """Display the stored drawing immediately. A thumbnail alone never enables adoption."""
    if not job:
        return None
    view = job_view(job, False)
    if job["status"] == "done":
        result = decode(job["result"]) or {}
        group = result.get("group")
        if result.get("status") == "verified" and group and group.get("core"):
            view["thumbnail"] = {key: group.get(key) for key in ("name", "core", "x_sites", "x1")}
    return view


@lru_cache(maxsize=64)
def _cached_stage1_preview(serialized_rules, inherit):
    return stage1_preview(decode(serialized_rules), inherit=inherit)


def validation_summary(result):
    """Keep per-atom data in the job snapshot; expose only compact abnormal row summaries."""
    validation = result["validation"]
    summary = {key: value for key, value in validation.items() if key != "rows"}
    abnormal_rows = []
    for row in validation.get("rows", ()):
        abnormal = [
            {"group": assignment["group"], "status": assignment["status"],
             **({"reason": assignment["reason"]} if assignment.get("reason") else {})}
            for assignment in row.get("assignments", ())
            if assignment.get("status") != "rebuilt"
        ]
        if row.get("status") != "rebuilt" or abnormal:
            abnormal_rows.append({
                "line": row.get("line"),
                "id": row.get("id"),
                "status": row.get("status"),
                "assignments": abnormal,
            })
    if abnormal_rows:
        summary["abnormal_rows"] = abnormal_rows
    return summary


def grouping_check(result):
    return {"exact": result["exact"], "verified_ids": result["verified_ids"],
            "draft_scope": result["draft_scope"], "validation": validation_summary(result)}


def group_has_variables(group):
    return bool(group.get("x_sites") or group.get("x1") or "[*:" in (group.get("core") or ""))


def revision_scheme(rules):
    explicit = rules.get("scheme")
    if explicit in {"unique", "grouped"}:
        return explicit
    if rules.get("title") in ("唯一通式草稿", "单一通式草稿"):
        return "unique"
    return "grouped"


def stage1_scheme_tracks(db, project, batch_id, current_row):
    rows = db.execute("""
        SELECT id, data, reviewed_at
        FROM revisions
        WHERE project_id=? AND batch_id=? AND stage=1
        ORDER BY created DESC, rowid DESC
    """, (project, batch_id)).fetchall()
    picked = {"unique": None, "grouped": None}
    for item in rows:
        rules = decode(item["data"])
        scheme = revision_scheme(rules)
        if picked[scheme] is None:
            refs = structure_references(rules["groups"])
            formulas = [
                {"name": g["name"], "core": g["core"], "label": refs[g["name"]]["label"],
                 "x_sites": g.get("x_sites"), "x1": bool(g.get("x1"))}
                for g in rules["groups"] if refs[g["name"]]["kind"] == "formula"
            ]
            fixed_count = len({
                cid for g in rules["groups"] if refs[g["name"]]["kind"] == "fixed"
                for cid in g["assignments"]
            })
            job = db.execute("""
                SELECT status,
                       json_extract(result, '$.exact') AS exact,
                       json_extract(result, '$.scope') AS scope,
                       json_extract(result, '$.validation.version') AS validation_version,
                       json_extract(result, '$.validation.render_version') AS render_version,
                       json_extract(result, '$.validation.status') AS validation_status,
                       json_array_length(result, '$.verified_ids') AS verified
                FROM jobs
                WHERE project_id=? AND target=? AND kind='coverage'
            """, (project, item["id"])).fetchone()
            picked[scheme] = {
                "revision_id": item["id"],
                "reviewed_at": item["reviewed_at"],
                "job_status": job["status"] if job else None,
                "formula_count": len(formulas),
                "fixed_count": fixed_count,
                "formulas": formulas,
                "verified": job["verified"] if job else None,
                "exact": bool(job["exact"]) if job and job["exact"] is not None else None,
                "scope": (job["scope"] if job and job["scope"] else rules.get("scope")),
                "validation_status": (job["validation_status"] if job and job["render_version"] == RENDER_VERSION
                                      and job["validation_version"] == VALIDATION_VERSION else None),
            }
        if picked["unique"] is not None and picked["grouped"] is not None:
            break
    scope_progress.apply_statuses(db, project, {s["revision_id"]:s for s in picked.values() if s})
    return {
        "active": revision_scheme(decode(current_row["data"])),
        "unique": picked["unique"],
        "grouped": picked["grouped"],
    }


def grouped_stage1_reference(db, revision):
    reference = db.execute("""WITH RECURSIVE ancestors(id, parent_id, depth) AS (
        SELECT id, parent_id, 0 FROM revisions
        WHERE id=:parent AND project_id=:project AND batch_id=:batch AND stage=1
        UNION ALL
        SELECT r.id, r.parent_id, a.depth+1 FROM ancestors a JOIN revisions r ON r.id=a.parent_id
        WHERE r.project_id=:project AND r.batch_id=:batch AND r.stage=1
    )
    SELECT r.*, j.result AS coverage_result
    FROM ancestors a JOIN revisions r ON r.id=a.id
    JOIN jobs j ON j.project_id=r.project_id AND j.target=r.id AND j.kind='coverage'
    WHERE json_array_length(r.data, '$.groups')>1 AND j.status='done'
      AND json_extract(j.result, '$.exact')=1
    ORDER BY a.depth LIMIT 1""", {
        "parent": revision["parent_id"], "project": revision["project_id"], "batch": revision["batch_id"],
    }).fetchone()
    if reference is None:
        return None
    view = version_view(reference)
    checked = decode(view.pop("coverage_result"))
    if not current_validation(checked):
        from markush.claims.coverage import calculate
        batch = scoped(db, "batches", revision["project_id"], revision["batch_id"])
        checked = calculate(decode(batch["records"]), view["data"], [], lambda _: None, alignment=checked.get("alignment"))
        if not checked["exact"]:
            return None
    return {"revision": view, "stage1_draft": stage1_preview(view["data"]),
            "job": {"status": "done", "result": grouping_check(checked)}}


def add_restore_sources(db, project, versions):
    """A restored prior-art snapshot can have a different basis from its new parent."""
    by_id = {v["id"]: v for v in versions}
    for version in versions:
        if version["stage"] == 3:
            version["prior_before_id"] = version["parent_id"]
    # Keep the original revision.restore event (target = new ID) intact. Older
    # restorations have no structured source. Never guess from a free-text reason.
    for event in db.execute(
            """SELECT action,target FROM audit WHERE project_id=?
               AND action IN ('revision.restore','revision.restore_source') ORDER BY id""", (project,)):
        if event["action"] == "revision.restore":
            if version := by_id.get(event["target"]):
                version["restored_from"] = None
                if version["stage"] == 3:
                    version["prior_before_id"] = None
        else:
            source = decode(event["target"])
            if version := by_id.get(source["revision_id"]):
                version["restored_from"] = source["restored_from"]
                if version["stage"] == 3:
                    version["prior_before_id"] = source["prior_before_id"]


_REVIEW_SCOPES = {1: "系统基础稿（不含人工正文）", 2: "分层稿", 3: "现有技术修订稿"}


def add_review_flags(db, project, versions):
    """Display recorded consent independently of today's verification status."""
    if not versions:
        return
    add_restore_sources(db, project, versions)
    # Membership today does not determine who signed a historical version.
    names = {row["id"]: row["username"] for row in db.execute(
        """SELECT id,username FROM users WHERE id IN (
           SELECT reviewed_by FROM revisions WHERE project_id=? AND reviewed_at IS NOT NULL)""", (project,))}
    names[LOCAL_PREVIEW_USER] = "本机预览"
    for version in versions:
        version["reviewed_locally"] = version["reviewed_by"] == LOCAL_PREVIEW_USER
        version["reviewed_by_name"] = names.get(version["reviewed_by"]) if version["reviewed_at"] else None
        version["review_scope"] = _REVIEW_SCOPES.get(version["stage"]) if version["reviewed_at"] else None
    reviewed = {v["id"]: v for v in versions if v["stage"] == 1 and v["reviewed_at"]}
    if not reviewed or not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='stage1_review_assessments'").fetchone():
        return
    suffix, args = (" AND revision_id=?", (project, next(iter(reviewed)))) if len(reviewed) == 1 else ("", (project,))
    for row in db.execute("SELECT revision_id, acknowledged FROM stage1_review_assessments WHERE project_id=?"
                          + suffix, args):
        if row["revision_id"] in reviewed:
            reviewed[row["revision_id"]]["reviewed_with_differences"] = bool(row["acknowledged"])


def version_view(row, full=True):
    value = dict(row)
    data = decode(value.pop("data"))
    return {**value, "title": data["title"], "data": data if full else None,
            "reviewed_locally": value["reviewed_by"] == LOCAL_PREVIEW_USER}


def check_review_text(db, project, version, body=None):
    serial, manual = saved_manuscript(db, project, version["batch_id"], version["id"])
    if body and body.manuscript_serial is not None and serial != body.manuscript_serial:
        raise HTTPException(409, "正文已在另一窗口更新，请重新核对。")
    if manual and (not body or not body.acknowledge_differences or body.manuscript_serial != serial):
        raise HTTPException(409, "当前版本另有人工正文。请核对后明确仅确认系统基础稿。")
    return serial, manual


def revision_comparison(db, project, row, result):
    if row["stage"] < 2 or not row["parent_id"] or not result:
        return None
    records = decode(scoped(db, "batches", project, row["batch_id"])["records"])
    previous = scoped(db, "revisions", project, row["parent_id"])
    before = coverage_snapshot(db, project, previous, records)
    after = result if all("structures" in claim for claim in result["claim_ranges"]) else coverage_snapshot(
        db, project, row, records)
    return range_comparison(before, after, records) if before and after else None

def review_note(db, project, row):
    if not row["reviewed_at"]:
        return ""
    prefix = row["id"] + " "
    item = db.execute(
        """SELECT target FROM audit WHERE project_id=? AND action='revision.review'
           AND substr(target,1,?)=? ORDER BY id DESC LIMIT 1""",
        (project, len(prefix), prefix),
    ).fetchone()
    return item["target"][len(prefix):] if item else ""
