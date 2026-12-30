"""Revision creation, assessment snapshots and molecular traces."""
from contextlib import contextmanager

from fastapi import Depends, HTTPException
from markush import contracts as c
from markush.claims import scope_progress
from markush.revisions import structure_locks
from markush.substituents.review.assignment_trace import input_assignment_trace
from markush.chemistry import molecule, normalize_markush_smiles
from markush.substituents.skeletal import term_label
from markush.claims.outline import claim_content
from markush.linked_r_batch import CHAIN_AI_JOB, linked_r_chain, summarize_applied_chain_cuts
from markush.revisions.decisions import decision_options, decisions_for
from markush.revisions.validation import current_validation
from markush.storage import saved_manuscript, decode, save_revision
from markush.claims.prior_art import evidence_signature, prior_documents
from markush.api.formulas.schemes import can_save_total_formula, complete_grouped_preview, total_formula_job
from markush.claims.coverage import compare_prior, coverage_snapshot, groups_for_claim
from markush.projects.access import missing, access, scoped, evidence_rows, action_access
from markush.revisions.queries import (
    job_view, _formula_job_view, _cached_stage1_preview, validation_summary, grouping_check,
    add_review_flags, revision_scheme, stage1_scheme_tracks, grouped_stage1_reference, version_view,
    revision_comparison, review_note,
)


def install_revisions(api, store, worker, current, assessments, edits):
    @contextmanager
    def read_version(project, user):
        # Keep the membership, confirmation, manual text and traces on one snapshot.
        # Recheck after releasing it, without repeating a potentially expensive assessment.
        with store.connection() as db:
            db.execute("BEGIN")
            head = access(db, project, user)
            yield db, head
            db.commit()
            access(db, project, user)

    @api.post("/api/projects/{project}/revisions", status_code=202)
    def create_revision(project: str, body: c.Revision, user=Depends(current)):
        rules = body.model_dump()
        for group in rules["groups"]:
            # Evidence is reconstructed from the saved parent, never from form / JSON input.
            group.pop("partial_evidence", None)
            core_text = group["core"]
            raw = molecule(core_text)
            needs_norm = raw is None or any(
                a.GetAtomicNum() == 0 and (not a.GetAtomMapNum() or a.HasProp("atomLabel"))
                for a in raw.GetAtoms()
            )
            if needs_norm:
                try:
                    group["core"] = normalize_markush_smiles(core_text)
                except ValueError:
                    pass
        if body.stage == 1 and body.parent_id is not None:
            return edits.save_form(project, body.parent_id, rules, user)
        with store.connection(write=True) as db:
            action = {1: "draft", 2: "layer_draft", 3: "prior_save"}[body.stage]
            row = action_access(db, project, user, action)
            if body.batch_id != row["batch_id"] or body.parent_id != row["head_id"]:
                raise HTTPException(409, "批次或草稿已更新，请刷新后再保存。")
            batch = scoped(db, "batches", project, body.batch_id)
            parent = scoped(db, "revisions", project, body.parent_id) if body.parent_id else None
            if (not parent and body.stage != 1) or (parent and body.stage not in (parent["stage"], parent["stage"] + 1)):
                raise HTTPException(409, "请从当前草稿按阶段推进。")
            if parent and body.stage > parent["stage"] and not parent["reviewed_at"]:
                raise HTTPException(409, "请先确认上一阶段草稿。")
            if body.stage >= 2 and not (body.case_evidence_ids and body.reason):
                raise HTTPException(400, "分层和修订需关联参考案例及修改理由。")
            if body.stage == 2 and not body.support_evidence_ids:
                previous_rules = decode(parent["data"])

                def independent_scope(draft):
                    return [(claim["id"], [c.Group.model_validate(group).model_dump(exclude={"partial_evidence"})
                                           for group in groups_for_claim(draft, claim)])
                            for claim in draft["claims"] if not claim["parent"]]

                if body.scope != "finite" or previous_rules["scope"] != "finite" or independent_scope(rules) != independent_scope(previous_rules):
                    raise HTTPException(400, "手动改动独立项的限定时，请关联本案依据。")
            if body.stage == 3 and not body.support_evidence_ids:
                raise HTTPException(400, "第三阶段修订需关联本案依据。")
            evidence_rows(db, project, body.case_evidence_ids, "case")
            evidence_rows(db, project, body.support_evidence_ids, "support")
            if body.stage == 3 and not body.prior_document_ids:
                raise HTTPException(400, "请选择本次申请的现有技术材料。")
            if body.stage < 3 and body.prior_document_ids:
                raise HTTPException(400, "现有技术材料在第三阶段绑定。")
            if body.stage == 1 and rules.get("scheme") is None:
                rules["scheme"] = revision_scheme(rules)
            prior = prior_documents(db, project, body.prior_document_ids)
            records = decode(batch["records"])
            if prior:
                previous = coverage_snapshot(db, project, parent, records)
                if not previous:
                    raise HTTPException(409, "请等待改前草稿完成核算。")
                rules["prior_review"] = {"before": compare_prior(previous, prior),
                                         "evidence_signature": evidence_signature(prior)}
            result = save_revision(db, project, user["id"], rules, records, prior)
        worker.wake.set()
        return result

    @api.get("/api/projects/{project}/revisions/{revision}")
    def view_revision(project: str, revision: str, user=Depends(current), preview_only: bool = False):
        # preview_only remains a compatible flag. Both detail modes are read-only.
        assessment = None
        with read_version(project, user) as (db, proj):
            row = scoped(db, "revisions", project, revision)
            rules = decode(row["data"])
            job = db.execute("SELECT * FROM jobs WHERE project_id=? AND kind='coverage' AND target=?", (project, revision)).fetchone()
            if row["stage"] == 1 and job["status"] == "done" and job["result"]:
                raw_records = scoped(db, "batches", project, row["batch_id"])["records"]
                assessment = assessments.read(db, row, job, raw_records)
                result = assessment.result
            else:
                result = decode(job["result"]) or {}
            parent = db.execute("SELECT result FROM jobs WHERE project_id=? AND kind='coverage' AND target=?",
                                (project, row["parent_id"])).fetchone()
            baseline = decode(parent["result"]) if parent else None
            delta = None
            if result and baseline:
                keys, old_keys = set(result["generated_smiles"]), set(baseline["generated_smiles"])
                current_ids, old_ids = set(result["covered_ids"]), set(baseline["covered_ids"])
                delta = {"added_structures": sorted(keys - old_keys), "removed_structures": sorted(old_keys - keys),
                         "retained_ids": sorted(current_ids & old_ids), "newly_covered_ids": sorted(current_ids - old_ids),
                         "excluded_ids": sorted(old_ids - current_ids), "complete": result["complete"] and baseline["complete"]}
            comparison = revision_comparison(db, project, row, result)
            draft = _cached_stage1_preview(row["data"], row["stage"] >= 2)
            stage1_schemes = stage1_scheme_tracks(db, project, row["batch_id"], row) if row["stage"] == 1 else None
            if stage1_schemes and result and current_validation(result):
                active = stage1_schemes[stage1_schemes["active"]]
                if active and active["revision_id"] == revision:
                    active["validation_status"] = result["validation"]["status"]
            grouped_reference = None
            need_grouped_reference = (
                row["stage"] == 1 and row["parent_id"] and result.get("exact")
                and len(draft["structures"]) == 1
                and next(iter(draft["structures"].values()))["kind"] == "formula"
                and (proj["head_id"] != revision or not (stage1_schemes and stage1_schemes.get("grouped")))
            )
            if need_grouped_reference:
                grouped_reference = grouped_stage1_reference(db, row)
                if grouped_reference and any(item["kind"] == "fixed" for item in grouped_reference["stage1_draft"]["structures"].values()):
                    original = grouped_reference["revision"]["id"]
                    source = scoped(db, "revisions", project, original)
                    records = scoped(db, "batches", project, row["batch_id"])["records"]
                    preview = complete_grouped_preview(source["data"], records)
                    if preview:
                        adjusted_rules, adjusted_draft, adjusted_result = preview
                        grouped_reference["revision"]["data"] = adjusted_rules
                        grouped_reference["stage1_draft"] = adjusted_draft
                        grouped_reference["job"]["result"] = grouping_check(adjusted_result)
                        grouped_reference["automatic_grouping"] = True
            total_job = total_formula_job(db, project, revision) if row["stage"] == 1 else None
            assisted_job = total_formula_job(db, project, revision, assisted=True) if row["stage"] == 1 else None
            chain_report = linked_chain_report(db, row, rules) if row["stage"] == 1 else None
            display_result = result or None
            if row["stage"] == 1 and result:
                display_result = {**result, "validation": validation_summary(result)}
                if assessment and assessment.reassessment:
                    # Preserve the saved task disposition separately from the fresh chemistry assessment.
                    if saved := decode(job["result"]).get("drawing_summary"):
                        display_result["drawing_summary"] = saved
            decisions = decisions_for(db, revision) if row["stage"] == 1 else []
            options = []
            if (assessment and not row["reviewed_at"] and proj["head_id"] == revision
                    and proj["batch_id"] == row["batch_id"]):
                options = decision_options(decode(raw_records), rules, result, decisions)
            serial, manual = saved_manuscript(db, project, row["batch_id"], revision) if row["stage"] == 1 else (0, {})
            detail = version_view(row)
            add_review_flags(db, project, [detail])
            payload = {"manuscript": {"serial": serial, "edits": len(manual)}, "revision": detail, "job": {**job_view(job, False), "result": display_result}, "delta": delta,
                       "layering_comparison": comparison if row["stage"] == 2 else None,
                       "prior_comparison": comparison if row["stage"] == 3 else None,
                       "review_note": review_note(db, project, row),
                       "claims": [claim_content(rules, claim) for claim in rules["claims"]],
                       "stage1_draft": draft if row["stage"] == 1 else None,
                       "stage1_assessment": assessment.summary if assessment else None,
                       "can_continue_scope": bool(assessment and not row["reviewed_at"] and proj["head_id"]==revision
                                                  and proj["batch_id"]==row["batch_id"]
                                                  and scope_progress.can_resume(result["draft_scope"])),
                       "assignment_decisions": decisions, "assignment_decision_options": options,
                       "structure_locks": structure_locks.public(structure_locks.for_revision(db, revision))
                                          if row["stage"] == 1 else [],
                       "stage1_schemes": stage1_schemes,
                       "grouped_stage1_reference": grouped_reference,
                       "linked_chain_report": chain_report,
                       "total_formula_job": _formula_job_view(total_job),
                       "assisted_total_formula_job": job_view(assisted_job, False) if assisted_job else None,
                       "can_save_total_formula": row["stage"] == 1 and can_save_total_formula(rules),
                       "layering_draft": draft if row["stage"] >= 2 else None,
                       "references": evidence_rows(db, project, rules["case_evidence_ids"] + rules["support_evidence_ids"], allow_withdrawn=True)}
        return payload

    @api.get("/api/projects/{project}/revisions/{revision}/input-traces/{line}")
    def view_input_trace(project: str, revision: str, line: int, user=Depends(current)):
        with read_version(project, user) as (db, proj):
            version = scoped(db, "revisions", project, revision)
            if version["stage"] != 1:
                missing()
            batch = scoped(db, "batches", project, version["batch_id"])
            records = decode(batch["records"])
            record = next((item for item in records if item["line"] == line), None)
            if record is None:
                missing()
            job = db.execute("""SELECT id,result FROM jobs WHERE project_id=? AND target=?
                                AND kind='coverage' AND status='done'""", (project, revision)).fetchone()
            check = assessments.read(db, version, job, batch["records"]).result if job and job["result"] else None
            decisions = decisions_for(db, revision)
            actions = []
            if (check and not version["reviewed_at"] and proj["head_id"] == revision and proj["batch_id"] == batch["id"]):
                actions = [d["action"] for d in decision_options([record], decode(version["data"]), check, decisions)]
            earlier = None
            if version["parent_id"] and not record["problems"]:
                earlier = db.execute("""
                    WITH RECURSIVE ancestors(id, parent_id, depth) AS (
                        SELECT id, parent_id, 1 FROM revisions WHERE project_id=? AND batch_id=? AND id=? AND stage=1
                        UNION ALL
                        SELECT r.id, r.parent_id, a.depth+1 FROM revisions r JOIN ancestors a ON r.id=a.parent_id
                        WHERE r.project_id=? AND r.batch_id=? AND r.stage=1
                    )
                    SELECT a.id, r.data, a.depth, EXISTS (
                        SELECT 1 FROM jobs j, json_each(j.result, '$.verified_ids') verified
                        WHERE j.project_id=? AND j.target=a.id AND j.kind='coverage' AND j.status='done'
                          AND verified.value=?
                    ) AS was_verified
                    FROM ancestors a JOIN revisions r ON r.id=a.id
                    WHERE a.depth=1 OR was_verified
                    ORDER BY was_verified DESC, a.depth LIMIT 1
                """, (project, batch["id"], version["parent_id"], project, batch["id"], project, record["id"])).fetchone()
        report = check["validation"] if check and current_validation(check) else None
        snapshot = next((r for r in report["rows"] if r["line"] == line and r["id"] == record["id"]), None) if report else None
        trace = input_assignment_trace(record, decode(version["data"]), decode(earlier["data"]) if earlier else None,
                                       check, snapshot=snapshot)
        if report:
            trace["issues"] = [issue for issue in report["issues"] if issue.get("line") == line]
        if check and (scope := check.get("draft_scope")) and not record["problems"]:
            trace["draft_coverage"] = ("covered" if record["id"] in scope["covered_ids"]
                                       else "missing" if record["id"] in scope["missing_ids"] else "unverified")
        if "previous_assignment" in trace:
            trace["previous_assignment"]["revision_id"] = earlier["id"]
            trace["previous_assignment"]["version_distance"] = earlier["depth"]
        for assignment in [*trace["assignments"], trace.get("previous_assignment", {})]:
            core = molecule(assignment.get("core"))
            for term in assignment.get("terms", ()):
                if term["kind"] == "fragment" and (text := term_label(term["term"], core)):
                    term["text"] = text
        return {**trace, "revision_id": revision, "batch_id": batch["id"],
                "decision": next((d for d in decisions if d["line"] == line), None),
                "decision_actions": actions}

    def linked_chain_report(db, revision, rules):
        result_row = db.execute("""
            SELECT id, target, payload, result FROM jobs WHERE project_id=? AND kind=? AND status='done'
              AND ((target=? AND json_extract(result,'$.status') IN ('ready','unresolved')) OR
                   (target=? AND json_extract(result,'$.revision_id')=?))
            ORDER BY created DESC LIMIT 1
        """, (revision["project_id"], CHAIN_AI_JOB, revision["id"], revision["parent_id"], revision["id"])).fetchone()
        if not result_row:
            return None
        result = decode(result_row["result"])
        group_name = decode(result_row["payload"])["group"]
        classes = result.get("classes")
        if classes is None:
            source = scoped(db, "revisions", revision["project_id"], result_row["target"])
            records = scoped(db, "batches", revision["project_id"], revision["batch_id"])
            previous = next(item for item in decode(source["data"])["groups"] if item["name"] == group_name)
            current = next(item for item in rules["groups"] if item["name"] == group_name)
            edges = linked_r_chain(molecule(current["core"]))
            classes = summarize_applied_chain_cuts(previous, current, decode(records["records"]), edges)
        return {"job_id": result_row["id"], "group": group_name, "status": result["status"],
                "skipped_families": result.get("skipped_families", 0),
                "deferred_classes": result.get("deferred_classes", []),
                "deferred_assignments": result.get("deferred_assignments", {}),
                "source": result.get("source", "workbuddy"), "assigned": result["assigned"], "classes": classes}
