"""Read-only first-drawing coordinator. All picks still pass the normal preview and commit path."""
from time import monotonic

from fastapi import HTTPException

from .chain_advisor import MAX_TRIALS
from .cut_preferences import needs_separate_choices
from .contracts import DrawingComparison, DrawingPreview
from .stage1_decisions import check_plan_locks
from .stage1_drawing import make_plan
from .stage1_names import naming_issues
from .drawing_rules import shared_questions
from .stage1_validation import clean_stage1


def _lessons(trial):
    """Reapply only exact prior selections, with per-drawing exceptions taking priority."""
    excluded = set(trial["excluded_ids"])
    return [dict(family=f["key"], option=o["key"], ids=ids)
            for f in trial["families"] for o in f["options"]
            if (ids := [k for k in o["suggested_ids"] if k not in excluded])]


def _confirmed(report):
    # A ranking on scope, a model vote and an unknown preference are never consent.
    passed = [t for t in report["trials"] if t["passed"]]
    matched = [t for t in passed if t.get("preference_match")]
    if (len(matched) == 1 and report["screening_complete"]
            and all(t["passed"] and "preference_match" in t for t in report["trials"])
            and matched[0]["scope_complete"]):
        # An explicit cut and permission to freely combine values are distinct.
        # The final plan still requires scope review when there are extra products.
        return matched[0]["proposal"]["picks"]
    return []


def assist(batch, previous, records, prior, history, decisions, trial, body, compare):
    """Use a bounded local pass first. Offer at most one asynchronous model call chain."""
    started = monotonic()
    selections = _lessons(trial)
    held = set(trial["excluded_ids"]) | set(trial["undoable_ids"])
    questions, comparisons = [], []
    attempts = 0
    follow_up = None
    renamed = any(k != v for k,v in trial.get("site_labels", {}).items())
    instruction = body.instruction.strip()
    scoped = needs_separate_choices(instruction)
    base = dict(expected_head=body.expected_head, job_id=body.job_id, excluded_ids=trial["excluded_ids"])
    for family in trial["families"]:
        ids = [k for k in family["ids"] if k not in held]
        if not ids:
            continue
        focus = family["key"]
        options = family["options"]
        item = dict(family=focus, ids=ids, reason=family["reason"])
        if family.get("alignments") or len(options)<2 or not any(
                term.startswith("R") and "=" in term for term in options[0]["assignments"][ids[0]]):
            questions.append(item)
            continue
        if attempts + min(len(options), MAX_TRIALS) > 3 * MAX_TRIALS or monotonic()-started > 12:
            questions.append(dict(item, reason="已到自动试算上限，请核对本类切法。"))
            continue
        request = DrawingComparison(**base, selections=selections, instruction=instruction, family=focus)
        try:
            report = compare(request)
        except HTTPException as exc:
            if exc.status_code != 409:
                raise
            questions.append(dict(item, reason=str(exc.detail)))
            continue
        attempts += report["attempts"]
        picks = _confirmed(report)
        comparisons.append(dict(family=focus, attempts=report["attempts"], skipped=report["skipped"],
                                options=[dict(option=t["proposal"]["choice"], after=t["after"],
                                              extra_count=t["extras"], scope_complete=t["scope_complete"])
                                         for t in report["trials"] if t["passed"]]))
        if picks:
            selections.extend(picks)
            continue
        passed = [t for t in report["trials"] if t["passed"]]
        if scoped:
            item["reason"] = "偏好包含条件、例外或否定，请分情况核对归属。"
        elif report["local_preview"] and instruction:
            item["reason"] = "有符合偏好的方案，但范围外扩或尚未核完，请确认。"
        elif report["note"]:
            item["reason"] = report["note"]
        questions.append(item)
        # Unknown natural language or a relevant prior lesson can benefit from
        # reasoning. Never upload complete structures or resolve a proven conflict.
        undecided = any("preference_match" not in t for t in passed)
        taught = any(o["suggested_ids"] for o in options)
        if (not scoped and not renamed and not follow_up and not report["skipped"] and len(passed)>1
                and ((instruction and undecided) or (not instruction and taught))):
            follow_up = focus

    shared = shared_questions(batch,previous,records,prior,history,decisions,trial,body,
                              questions,selections,started+12)
    if shared:
        grouped = {k for decision in shared for k in decision["ids"]}
        questions = [dict(q,ids=left) for q in questions if (left:=[k for k in q["ids"] if k not in grouped])]
    plan = None
    auto = set(trial["auto_ids"]) - held
    if auto or selections:
        request = DrawingPreview(**base, selections=selections, instruction=instruction)
        plan = make_plan(batch,previous,records,prior,history,trial,request)
        if decisions:
            check_plan_locks(previous,plan,decisions)
        if problems := naming_issues(plan["rules"]):
            plan["summary"].setdefault("blocked_reasons", []).extend(p["reason"] for p in problems)
    summary = plan["summary"] if plan else {}
    alternatives = []
    if plan and summary["extra_count"] and not summary.get("blocked_reasons"):
        from .drawing_alternatives import scope_options
        alternatives = scope_options(batch,previous,records,prior,history,decisions,trial,request,plan)
    # Only a clean, unchanged proposal may skip the extra preview click.
    ready = (plan and not questions and not shared and not summary.get("blocked_reasons") and not summary["risks"]
             and len(records) == summary["drawing_summary"]["applied"]
             and clean_stage1(plan["outcome"]))
    return dict(ready_plan=plan if ready else None,
                selections=selections, questions=questions, shared=shared, question_count=len(questions)+len(shared),
                attempts=attempts, comparisons=comparisons, follow_up=follow_up,
                drawing_summary=summary.get("drawing_summary"), alternatives=alternatives,
                preflight={k:summary[k] for k in ("scope_complete","scope_lost","extra_count","risks",
                                                  "checks","blocked_reasons","lost","preference_review") if k in summary},
                elapsed_ms=round(1000*(monotonic()-started)))
