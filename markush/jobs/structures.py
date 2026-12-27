"""Local calculations and explicit scaffold-to-draft and draft-to-search transitions."""
from markush.agents.candidate_comparison import assess_candidates, compare_demo
from markush.agents.model_policy import delivery_scope
from markush.chemistry import coverage, decompose
from markush.contracts import Revision
from markush.formulas.total_formula import ALIGNMENT_VERSION, checked_total_candidate, formula_metrics, same_formula
from markush.storage import decode, enqueue, save_revision, uid


def save_first_groups(db, project, batch, result, records, *, author, title, action):
    """Store the complete grouping in order. Callers guard the job and empty head in this transaction."""
    groups = [group for item in result["candidates"] for group in item["groups"]]
    if not groups:
        return None
    rules = Revision(batch_id=batch, stage=1, title=title, groups=groups)
    return save_revision(db, project, author, rules.model_dump(), records, [], action, auto_total=True)


def enqueue_total_formula(db, project, revision, records, groups, *, refresh=False, deep=False):
    key = f"total_formula:v{ALIGNMENT_VERSION}:{revision}"
    previous = db.execute("""SELECT id,status FROM jobs WHERE project_id=? AND target=? AND kind='total_formula'
                             AND request_key LIKE ? ORDER BY created DESC,rowid DESC LIMIT 1""",
                          (project, revision, key + "%")).fetchone()
    if previous and (not (refresh or deep) or previous["status"] in {"queued", "running"}):
        return previous["id"]
    request_key = key + ":" + uid() if previous else key
    return enqueue(db, project, "total_formula", revision,
                   {"records": records, "baseline": formula_metrics(groups), "deep": deep, "refresh": refresh,
                    "baseline_group": groups[0] if len(groups) == 1 else None}, request_key)


def verified_formula_for_input(db, job, records):
    """Reuse only this account's checked program formula for the exact same input."""
    previous = db.execute("""
        SELECT old_job.payload, old_job.result
        FROM revisions current_revision
        JOIN projects current_project ON current_project.id=current_revision.project_id
        JOIN batches current_batch ON current_batch.id=current_revision.batch_id
        JOIN projects old_project ON old_project.created_by=current_project.created_by
        JOIN batches old_batch ON old_batch.project_id=old_project.id AND old_batch.sha256=current_batch.sha256
        JOIN revisions old_revision ON old_revision.batch_id=old_batch.id AND old_revision.project_id=old_project.id
        JOIN jobs old_job ON old_job.target=old_revision.id AND old_job.project_id=old_project.id
        WHERE current_revision.id=? AND current_project.id=? AND current_project.created_by IS NOT NULL
          AND current_project.deleted_at IS NULL AND old_project.deleted_at IS NULL
          AND (current_project.id=old_project.id OR NOT EXISTS (
              SELECT 1 FROM members m WHERE m.project_id IN (current_project.id, old_project.id)
                  AND m.user_id<>current_project.created_by))
          AND old_job.kind='total_formula' AND old_job.status='done'
          AND json_extract(old_job.result,'$.status')='verified'
          AND json_extract(old_job.result,'$.alignment.status')='consistent'
          AND json_extract(old_job.result,'$.algorithm_version')=?
        ORDER BY old_job.created DESC, old_job.rowid DESC
    """, (job["target"], job["project_id"], ALIGNMENT_VERSION))
    for row in previous:
        if decode(row["payload"]).get("records") != records:
            continue
        result = decode(row["result"])
        alignment = result["alignment"]
        if alignment.get("review_ids") or alignment.get("unassessed_ids"):
            continue
        try:
            if result.get("kind") == "merged" or result.get("model_call"):
                continue
            if checked := checked_total_candidate(records, result["group"], alignment):
                # A single independently recomputed program drawing is safe to re-check.
                # Context, manual groups and resume maps never travel between projects.
                if result.get("kind") and result["kind"] != "merged":
                    checked["kind"] = result["kind"]
                return checked
        except (KeyError, ValueError, RuntimeError):
            continue
    return None


class _DemoInterrupted(Exception):
    """Keep the locally calculated candidates when only the optional comparison stops."""


def scaffold_candidates(payload, progress, propose, calculate, *, previous=None, allow_demo=None):
    progress("沿用同批分组，继续核对整批通式" if previous else "正在提取通式与取代基")
    candidates = previous["candidates"] if previous else propose(payload["records"], progress=progress)
    if not previous and any(candidate.get("alternatives") for candidate in candidates):
        progress("逐个核算候选的分子归属与成文范围")
        assess_candidates(payload["records"], candidates, calculate)
    result = {"candidates": candidates}
    if payload.get("workspace_compare"):
        from markush.formulas.designs.comparison import compare_designs
        from markush.formulas.designs.preview_scope import preview_extras
        try:
            spec = payload.get("design", {})
            result["shelf"] = compare_designs(payload["records"], candidates, progress,
                                              goal=spec.get("goal","balanced"), scope_check=preview_extras,
                                              extended=spec.get("intensity")=="extended",
                                              previous=previous and previous["shelf"])
            if previous:
                result["shelf"]["continued"] = True
        except (ValueError, RuntimeError, IndexError, OverflowError):
            result["shelf"] = dict(limited=True, options=[], baseline=[], status="incomplete",
                                   notes=["部分候选未能核算，保留初始分组。"])
        if payload.get("design"):
            result["design"] = payload["design"]
    if payload.get("synthetic_demo") and allow_demo:
        def check_demo():
            if not allow_demo():
                raise _DemoInterrupted()

        try:
            with delivery_scope(check_demo):
                comparison = compare_demo(payload["records"], candidates, progress)
                check_demo()
                result["comparison"] = comparison
        except _DemoInterrupted:
            pass
    return result


def total_formula(store, row, payload, progress, propose_total_formula):
    with store.connection() as db:
        deep = payload.get("deep", False)
        version = db.execute("SELECT data FROM revisions WHERE project_id=? AND id=?",
                             (row["project_id"], row["target"])).fetchone()
        rules = decode(version["data"]) if version else {}
        prior = db.execute("""SELECT result FROM jobs WHERE project_id=? AND target=?
            AND kind='total_formula' AND status='done' ORDER BY created DESC,rowid DESC LIMIT 1""",
                           (row["project_id"], row["target"])).fetchone() if deep else None
        result = None if deep or payload.get("refresh") else verified_formula_for_input(
            db, row, payload["records"])
    limits = rules.get("write_combination_limits", False)
    if result:
        from markush.formulas.design import recheck_drawing
        progress("重验相同输入的已核对通式", completed=2, total=3)
        result = recheck_drawing(result, payload["records"], rules.get("groups", []), limits)
    if not result:
        result = propose_total_formula(payload["records"], progress, groups=rules.get("groups", []),
                                       limits=limits, deep=deep,
                                       previous=decode(prior["result"]) if prior else None)
    result["baseline"] = payload["baseline"]
    if result["status"] == "verified" and (baseline_group := payload.get("baseline_group")):
        result["equivalent"] = same_formula(baseline_group, result["group"])
    return result


def local_job(kind, payload, progress, calculate):
    if kind == "stage1_draw":
        from markush.substituents.drawing.catalog import catalog
        progress("按手绘通式逐条核对结构与切分候选")
        from markush.substituents.drawing.diagnostics import DrawingResult, DrawingTrace
        trace = DrawingTrace(payload)
        result = catalog(payload, trace=trace)
        diagnostics = trace.finish(result)
        from markush.substituents.fragments.index import fragment_index
        result["_fragment_index"] = fragment_index(payload, result)
        return DrawingResult(result, diagnostics)
    elif kind in {"decompose", "decompose_selection"}:
        result = decompose(payload["records"], payload["core"], selected_ids=payload["input_ids"])
        if kind == "decompose_selection":
            check = coverage(payload["records"], result["groups"])
            result["coverage"] = {key: check[key] for key in ("exact", "verified_ids", "missing_ids", "extras")}
    elif kind == "coverage":
        result = calculate(payload["records"], payload["rules"], payload["prior"], progress,
                           alignment=payload.get("alignment"))
    else:
        raise ValueError("不支持的后台任务。")
    return result


def follow_up(db, row, payload, result):
    """Schedule dependent work only while publishing the original result."""
    if (row["kind"] == "coverage" and payload.get("auto_total")
            and result["exact"] and result["generated_count"] > 1):
        rules = payload["rules"]
        if rules["stage"] == 1 and db.execute(
            """SELECT 1 FROM projects WHERE id=? AND head_id=? AND batch_id=? AND deleted_at IS NULL""",
            (row["project_id"], row["target"], rules["batch_id"]),
        ).fetchone():
            enqueue_total_formula(db, row["project_id"], row["target"], payload["records"], rules["groups"])
