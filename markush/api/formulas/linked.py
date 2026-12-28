"""Repair and compare linked assignments on a saved revision."""
from markush.errors import InvalidInput
from time import perf_counter

from fastapi import APIRouter, Depends, HTTPException

from markush import contracts as c
from markush.substituents.drawing import catalog as stage1_drawing
from markush.agents.providers import workbuddy_sdk
from markush.chemistry import atom_variable_count, molecule, rebuild
from markush.substituents.fragments.split import prune_group_sub_definitions
from markush.linked_r_batch import (
    CHAIN_AI_JOB, ai_split_linked_r, apply_position_split, apply_review_cut, batch_split,
    chain_review_summary, chain_split_plan, classify_chain_cuts, linked_r_chain, linked_r_graph,
    matches_before_chain_extension, pending_terminal_hydrogen_paths, preview_similar_chain_cuts,
    remerge_linked_r_assignments, suggest_chain_cuts,
)
from markush.substituents.matching.linked_graph import graph_split_plan
from markush.revisions.commit import Source, completed_coverage
from markush.revisions.decisions import decisions_for
from markush.revisions.lineage import trace_sources
from markush.storage import decode, digest, encode
from markush.agents.chain_advisor import compare_chain_plans
from markush.substituents.matching.repair import RepairFeedback, evaluate_repair, preview_repair, repair_group, selected_classes
from markush.claims.coverage import coverage_snapshot
from markush.projects.access import live_user, scoped, stable_read
from markush.agents.model_policy import delivery_scope
from .previews import preview_user
from .schemes import editable_stage1_rules


def linked_router(edits, current, local_trials):
    api = APIRouter()
    store, assessments = edits.store, edits.assessments

    def previous_formula_for_unsplit(db, project, revision, rules, records, group, edges, plan):
        pending = plan["pending_groups"]
        if (not pending or not (plan["preserved"] or plan["assignments"])
                or any(item["cuts"] or not item["original"] for item in pending)
                or rules["scope"] != "finite" or group.get("combinations") is not None
                or any(group["name"] in claim.get("combinations", {}) for claim in rules["claims"])):
            return None
        identifiers = {identifier for item in pending for identifier in item["ids"]}
        row = scoped(db, "revisions", project, revision)
        history = trace_sources(db, row, rules, {group["name"]})
        saved = next(g for g in rules["groups"] if g["name"] == group["name"])
        if (identifiers & history.rejected or any(d["id"] in identifiers for d in decisions_for(db, revision))
                or any(saved["assignments"].get(k) != group["assignments"][k] for k in identifiers)):
            return None
        source = history.sources.get(group["name"])
        if not source:
            return None
        original, = source[0]["groups"]
        if (original.get("combinations") is not None
                or not matches_before_chain_extension(group["core"], original["core"], edges)):
            return None
        keys = {record["id"]: record["key"] for record in records if not record["problems"]}
        assignments = {k: parts for k, parts in original["assignments"].items() if k in identifiers}
        try:
            if any(rebuild(original["core"], parts, x_sites=atom_variable_count(original),
                           atom_choices=original.get("atom_choices"), input_key=keys.get(identifier)) != keys.get(identifier)
                   for identifier, parts in assignments.items()):
                return None
        except (ValueError, RuntimeError):
            return None
        used_names = {item["name"] for item in rules["groups"]}
        stem = f"{group['name'][:80]}（原通式）"
        name = next(candidate for candidate in (stem, *(f"{stem} {i}" for i in range(2, len(used_names) + 2)))
                    if candidate not in used_names)
        retained = {**original, "name": name, "assignments": assignments}
        extended = {**group, "assignments": {identifier: plan["assignments"].get(identifier, parts)
                                           for identifier, parts in group["assignments"].items()
                                           if identifier not in identifiers}}
        for formula in (retained, extended):
            prune_group_sub_definitions(formula)
        return {"original": retained, "extended": extended}

    @api.post("/api/projects/{project}/revisions/{revision}/linked-r-splits")
    def preview_linked_r_splits(project: str, revision: str, body: c.LinkedRSplit, user=Depends(preview_user(current))):
        def basis(db, rows):
            version = scoped(db, "revisions", project, revision)
            batch = scoped(db, "batches", project, version["batch_id"])
            return (version["batch_id"], batch["sha256"],
                    Source.capture(version, rows, completed_coverage(db, project, revision)))

        def current_basis(db):
            actor = live_user(db, user["id"])
            _, rows = editable_stage1_rules(db, project, revision, actor)
            return basis(db, rows)

        def check():
            if stable_read(store, current_basis) != expected:
                raise HTTPException(409, "拆分依据已更新，请重新核对。")

        def advise(call, *args, **kwargs):
            with delivery_scope(check):
                result = call(*args, **kwargs)
            check()
            return result

        with store.connection() as db:
            db.execute("BEGIN")
            rules, records = editable_stage1_rules(db, project, revision, user)
            if body.ai_assign or body.ai_classify:
                expected = basis(db, records)
            group = next((item for item in rules["groups"] if item["name"] == body.group), None)
            if group is None:
                raise HTTPException(404, "当前基础草稿未引用该通式。")
            saved_group = group
            saved_ids = group["assignments"].keys()
            if body.local_assignments is not None:
                if (not body.review_exceptions or not body.assignments
                        or not body.local_assignments.keys() <= saved_ids
                        or body.local_assignments.keys() & body.assignments.keys()):
                    raise InvalidInput("仅可为异常建议补充当前通式中未请求建议的编号。")
            if body.include_repair_structures and not body.review_exceptions:
                raise InvalidInput("仅生成异常建议时可附带示例结构。")
            if body.review_exceptions or body.ai_classify:
                if body.assignments is not None and not body.assignments.keys() <= saved_ids:
                    raise InvalidInput("建议只能使用当前通式已有的编号。")
                version = scoped(db, "revisions", project, revision)
                previous = coverage_snapshot(db, project, version, records)
            if body.assignments is not None:
                group = {**group, "assignments": body.assignments}
        core = molecule(group["core"])
        graph = linked_r_graph(core)
        edges = graph.edges if graph else linked_r_chain(core)
        if body.review_exceptions:
            if (not edges or not body.ai_assign or body.ai_classify or body.reference_id
                    or body.review_cut or body.summary_only or body.remerge or body.strategy or body.retained_fragment):
                raise InvalidInput("仅可对待处理的相连变量请求 AI 异常建议。")
            feedback = RepairFeedback(saved_group, records, previous, body.include_repair_structures)
            proposal = advise(suggest_chain_cuts, group, records, edges, body.instruction, exceptions=True,
                                          feedback=feedback, graph=graph)
            # Never send other in-progress edits to the model. Verify against the
            # state the user sees, including cuts already chosen in this dialog.
            if body.local_assignments:
                group = {**group, "assignments": {**body.local_assignments, **group["assignments"]}}
            return preview_repair(rules, records, previous, group, proposal)
        if graph:
            if (body.ai_assign or body.ai_classify or body.reference_id
                    or body.remerge or body.strategy or body.retained_fragment):
                raise InvalidInput("当前通式按实际连接端点拆分，请从候选中确认拆分方式。")
            cut = tuple(body.review_cut) if body.review_cut is not None else None
            plan = graph_split_plan(group, records, graph, review_cut=cut)
            if body.summary_only:
                return chain_review_summary(group, records, graph.edges, plan=plan)
            eligible = any(len(p["cuts"]) > 1 and not p.get("more_segments") for p in plan["pending_groups"])
            return {**plan, "ai_available": eligible and workbuddy_sdk.available()}
        if body.reference_id is not None:
            if (not edges or not body.review_cut or body.summary_only or body.remerge
                    or body.ai_assign or body.ai_classify or body.strategy or body.retained_fragment):
                raise InvalidInput("请先选择一组相连变量的拆分方式。")
            return preview_similar_chain_cuts(group, records, edges, body.reference_id, tuple(body.review_cut))
        if body.summary_only and len(edges) <= 1:
            return None
        if len(edges) > 1:
            if body.remerge or body.strategy or body.retained_fragment:
                raise InvalidInput("多个串联变量请按连接顺序拆分，并核对有歧义的分组。")
            if body.ai_classify:
                proposal = advise(classify_chain_cuts, group, records, edges, body.instruction)
                return preview_repair(rules, records, previous, group, proposal)
            if body.ai_assign:
                return advise(suggest_chain_cuts, group, records, edges, body.instruction)
            cut = tuple(body.review_cut) if body.review_cut is not None else None
            plan = chain_split_plan(group, records, edges, review_cut=cut)
            retained = None
            if cut is None and group["assignments"].keys() == saved_ids:
                with store.connection() as db:
                    retained = previous_formula_for_unsplit(db, project, revision, rules, records, group, edges, plan)
            if body.summary_only:
                summary = chain_review_summary(group, records, edges, plan=plan)
                if retained:
                    summary["retainable"] = len(retained["original"]["assignments"])
                return summary
            ai_available = workbuddy_sdk.available()
            return {**plan, "ai_available": ai_available, "retained_formula": retained,
                    "terminal_rule_available": ai_available and any(
                        pending_terminal_hydrogen_paths(entry, edges) for entry in plan["pending_groups"]
                    )}
        merged = None
        if body.remerge:
            merged = remerge_linked_r_assignments(group)
            group = {**group, "assignments": merged}
        if body.review_cut is not None:
            if len(body.review_cut) != 2:
                raise InvalidInput("请选择两个相连变量的片段。")
            return apply_review_cut(group, records, body.review_cut)
        if body.ai_assign:
            result = advise(ai_split_linked_r, group, records, instruction=body.instruction)
            return {**result, **({"merged_assignments": merged} if merged is not None else {})}
        if body.strategy is not None:
            result = apply_position_split(group, records, body.strategy)
            return {**result, **({"merged_assignments": merged} if merged is not None else {})}
        result = batch_split(group, records, body.retained_fragment)
        return {**result, **({"merged_assignments": merged} if merged is not None else {})}

    @api.post("/api/projects/{project}/revisions/{revision}/linked-r-splits/compare")
    def compare_chain(project: str, revision: str, body: c.ChainComparison, user=Depends(preview_user(current))):
        began = perf_counter()
        def snapshot(db):
            actor = live_user(db, user["id"])
            rules, records = editable_stage1_rules(db, project, revision, actor)
            row = scoped(db, "revisions", project, revision)
            if row["reviewed_at"]:
                raise HTTPException(409, "已审核的基础稿不能直接重新拆分。")
            job = completed_coverage(db, project, revision)
            source = Source.capture(row, records, job)
            decisions = decisions_for(db, revision)
            history = stage1_drawing.history_for(db, revision)
            locked = {d["id"] for d in decisions if d["kind"] == "lock"}
            held, taught = stage1_drawing.history_protection(repair_group(rules,body.group), history)
            protected = {d["id"] for d in decisions} | held
            batch = scoped(db, "batches", project, row["batch_id"])
            state = (source, frozenset(protected), frozenset((locked-held) | taught), batch["id"], batch["sha256"])
            return state, rules, records, row, job, batch["records"]

        context, rules, records, version, job, raw = stable_read(store, snapshot)
        with store.connection() as db:
            previous = assessments.read(db, version, job, raw).result
        request_key = digest(encode([body.group, body.assignments, sorted(body.excluded_ids)]).encode())
        key = (project, version["batch_id"], revision, user["id"], context, request_key)
        def check():
            if stable_read(store, snapshot)[0] != context:
                raise HTTPException(409, "草稿、拆分示例或核验结果已更新，请重新比较。")

        # No SQLite connection is held while the local tools or external model run.
        with delivery_scope(check):
            report = compare_chain_plans(rules, records, previous, body, protected_ids=context[1], taught_ids=context[2],
                                         cache=local_trials, snapshot=key)
        check()
        report["timing"]["request_ms"] = round(1000*(perf_counter()-began))
        return report

    @api.post("/api/projects/{project}/revisions/{revision}/linked-r-splits/save-repair", status_code=202)
    def save_linked_repair(project: str, revision: str, body: c.LinkedRRepairSave, user=Depends(current)):
        source, rules, records, previous, _ = edits.snapshot(project, revision, user)
        if source.reviewed_at:
            raise HTTPException(409, "该版本已审核，请刷新后重新核对。")
        original = repair_group(rules, body.group.name)
        if body.group.model_dump(exclude={"assignments"}) != c.Group.model_validate(original).model_dump(
                exclude={"assignments"}):
            raise InvalidInput("批量修正只能更新逐分子取值。通式或允许组合的改动请单独核对。")
        draft, outcome = evaluate_repair(rules, records, previous, body.group.name,
                                         body.group.assignments, body.repair_ids)
        draft.update(parent_id=revision, reason="采用相连变量修正建议并整批复核")
        return edits.submit(project, revision, user, source, "revision.repair", rules, draft,
                           records, previous, outcome=outcome)

    def saved_chain_selection(project, revision, body, user):
        with store.connection() as db:
            rules, records = editable_stage1_rules(db, project, revision, user)
            version = scoped(db, "revisions", project, revision)
            if version["reviewed_at"]:
                raise HTTPException(409, "该版本已审核，请从当前待核对的草稿重新预览。")
            job = scoped(db, "jobs", project, body.job_id)
            result = decode(job["result"]) or {}
            if (job["target"] != revision or job["kind"] != CHAIN_AI_JOB or job["status"] != "done"
                    or result.get("status") != "ready"):
                raise HTTPException(409, "建议已更新，请刷新草稿后再确认。")
            coverage = completed_coverage(db, project, revision)
            raw = scoped(db, "batches", project, version["batch_id"])["records"]
            previous = assessments.read(db, version, coverage, raw).result
        classes = result["classes"]
        if body.class_ids is not None and body.selected_ids is not None:
            raise InvalidInput("请选择类别或具体编号，不能同时提交两种选择。")
        if body.class_ids is not None:
            selected = set(body.class_ids)
            classes = [item for item in classes if item["ids"][0] in selected]
            if len(classes) != len(selected) or len(selected) != len(body.class_ids):
                raise InvalidInput("请选择当前建议中的类别。")
        if body.selected_ids is not None:
            selected = set(body.selected_ids)
            if len(selected) != len(body.selected_ids):
                raise InvalidInput("所选分子编号重复。")
            classes = selected_classes(classes, selected, result.get("recommendations", ()))
            if selected != {key for item in classes for key in item["ids"]}:
                raise InvalidInput("所选编号不属于该版本的建议，请刷新后再核对。")
        identifiers = [identifier for item in classes for identifier in item["ids"]]
        group = repair_group(rules, result["group"])
        if (len(set(identifiers)) != len(identifiers)
                or not set(identifiers) <= group["assignments"].keys() & result["assignments"].keys()):
            raise ValueError("建议中的编号重复或与当前通式不符。")
        assignments = {identifier: result["assignments"][identifier] for identifier in identifiers}
        source = Source.capture(version, records, coverage, ai=job)
        return rules, records, previous, source, result, group, classes, assignments

    @api.post("/api/projects/{project}/revisions/{revision}/linked-r-splits/preview-ai")
    def preview_saved_chain(project: str, revision: str, body: c.LinkedRClassSelection, user=Depends(current)):
        # Reuse the saved model response, including jobs created before this endpoint.
        rules, records, previous, _, result, group, classes, assignments = saved_chain_selection(
            project, revision, body, user)
        proposal = {"assignments": assignments, "classes": classes,
                    "recommendations": selected_classes(result.get("recommendations", []), assignments),
                    "remaining_groups": result.get("remaining_groups", 0)}
        checked = preview_repair(rules, records, previous, group, proposal)
        preview = checked["repair_preview"]
        pending = set(preview["remaining_ids"]).intersection(group["assignments"])
        if preview["can_apply"] and pending:
            edges = linked_r_chain(molecule(group["core"]))
            if len(edges) > 1:
                trial = {**group, "assignments": {**group["assignments"], **checked["assignments"]}}
                plan = chain_split_plan(trial, records, edges)
                preview["pending_groups"] = [
                    {"ids": ids, "sites": item["sites"], "reason": item["reason"],
                     "ring_hydrogen": len(item.get("ring_hydrogen_cuts", ())),
                     "optional_bond": len(item.get("optional_bond_cuts", ()))}
                    for item in plan["pending_groups"]
                    if (ids := [key for key in item["ids"] if key in pending])
                ]
        return {"classes": checked["classes"], "repair_preview": preview}

    @api.post("/api/projects/{project}/revisions/{revision}/linked-r-splits/apply-ai", status_code=202)
    def apply_linked_r_classes(project: str, revision: str, body: c.LinkedRClassSelection, user=Depends(current)):
        rules, records, previous, source, result, group, classes, assignments = saved_chain_selection(
            project, revision, body, user)
        draft, outcome = evaluate_repair(rules, records, previous, group["name"],
                                         {**group["assignments"], **assignments}, list(assignments))
        draft.update(parent_id=revision, reason="确认串联变量的批量归类建议")
        deferred = {key: parts for key, parts in result["assignments"].items() if key not in assignments}
        result.update(status="applied", assigned=len(assignments),
                      deferred_classes=selected_classes(result["classes"], deferred, result.get("recommendations", ())),
                      deferred_assignments=deferred, classes=classes)
        return edits.submit(project, revision, user, source, "revision.chain_ai", rules, draft, records,
                           previous, outcome=outcome, ai_result=result)

    return api
