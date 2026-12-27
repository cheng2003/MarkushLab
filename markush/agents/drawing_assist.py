"""Read-only first-drawing coordinator. All picks still pass the normal preview and commit path."""
from time import monotonic

from markush.revisions.changes import Stage1Conflict

from .chain_advisor import MAX_TRIALS
from markush.substituents.matching.cut_preferences import check_preference, needs_separate_choices, site_instruction
from markush.contracts import DrawingComparison, DrawingPreview
from markush.substituents.drawing.catalog import trial_plan
from markush.substituents.drawing.ownership import confirmed_lessons
from markush.substituents.drawing.rules import MAX_OPTION_CHECKS, shared_questions
from markush.revisions.validation import clean_stage1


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


def _explicit_batch(batch, records, trial, base, instruction, deadline):
    """A known preference should not stop at the per-family trial budget.
    Inspect every option on every row and verify the resulting single plan.
    Selecting an exact boundary does not approve the scope of the resulting draft.
    """
    families = trial["families"]
    sizes = [len(f["options"]) for f in families]
    if max(sizes, default=0) <= MAX_TRIALS and sum(sizes) <= 3 * MAX_TRIALS:
        return [], None
    eligible = set(trial.get("cut_ids", ())) | set(trial.get("reviewed_cut_ids", ()))
    if (eligible != {row["id"] for row in records}
            or sum(len(f["ids"])*len(f["options"]) for f in families) > MAX_OPTION_CHECKS):
        return [], None
    picks = []
    for family in families:
        if family.get("alignments") or len(family["options"])<2 or not set(family["ids"]) <= eligible:
            return [], None
        winners = {}
        for option in family["options"]:
            for key in family["ids"]:
                if monotonic()>=deadline:
                    return [], None
                proposal = dict(assignments={key:option["assignments"][key]}, classes=[family])
                matched, _ = check_preference(instruction,trial["core"],proposal,atom_choices=trial.get("atom_choices"))
                if matched is None or (matched and key in winners):
                    return [], None
                if matched:
                    winners[key] = option["key"]
        if len(winners)!=len(family["ids"]):
            return [], None
        for choice in dict.fromkeys(winners.values()):
            picks.append(dict(family=family["key"],option=choice,ids=[k for k,v in winners.items() if v==choice]))
    try:
        request = DrawingPreview(**base, selections=picks, instruction=instruction,
                                 learned_ids=[k for p in picks for k in p["ids"]])
        plan = trial_plan(batch,None,records,None,{},[],trial,request)
    except (Stage1Conflict,ValueError,RuntimeError):
        return [], None
    summary, outcome = plan["summary"], plan["outcome"]
    validation, scope = outcome["validation"], outcome["draft_scope"]
    # A known expansion needs explicit review, just as it does for a small
    # family. Never bypass an incomplete scope check or a chemistry issue.
    extras_only = (scope["complete"] and scope["extra_count"] and not scope["review"]
                   and not scope["failed_combinations"] and not scope["missing_ids"]
                   and not scope.get("unverified_ids") and not validation["issues"]
                   and all(ok for key, ok in validation["checks"].items() if key != "scope"))
    if (set(summary["applied_ids"]) != eligible or set(outcome["verified_ids"]) != eligible
            or summary.get("preference_review") or summary.get("blocked_reasons") or outcome["claim_issues"]
            or not (clean_stage1(outcome) or extras_only)):
        return [], None
    return picks, plan


def assist(batch, previous, records, prior, history, decisions, trial, body, compare):
    """Use a bounded local pass first. Offer at most one asynchronous model call chain."""
    started = monotonic()
    selections = _lessons(trial)
    confirmed = confirmed_lessons(trial, selections, history, deadline=started + 12)
    # Reused choices keep their own provenance. Only newly filled rows are
    # marked, including the fast path that can issue a direct save ticket.
    learned = []
    held = set(trial["excluded_ids"]) | set(trial["undoable_ids"])
    questions, comparisons = [], []
    attempts = 0
    follow_up = None
    instruction = body.instruction.strip()
    resolved = site_instruction(instruction, trial.get("site_labels", {}))
    scoped = needs_separate_choices(resolved if resolved is not None else instruction)
    base = dict(expected_head=body.expected_head, job_id=body.job_id, excluded_ids=trial["excluded_ids"])
    plan = None
    if (instruction and resolved and not scoped and not previous and body.expected_head is None
            and not history and not decisions and not held and not trial.get("pending")):
        selections, plan = _explicit_batch(batch, records, trial, base, instruction, started+3)
        learned = [k for p in selections for k in p["ids"]]
        attempts = int(plan is not None)
    # Keep the explicit batch choices open. Per-family simulations otherwise
    # spend their budget on the first few rows before the user sees a plan.
    batch_ids = {k for p in trial.get("batch_cuts",{}).get("plans",()) for k in p["options_by_id"]}
    for family in (() if plan else trial["families"]):
        ids = [k for k in family["ids"] if k not in held]
        if not ids:
            continue
        focus = family["key"]
        options = family["options"]
        item = dict(family=focus, ids=ids, reason=family["reason"])
        if not instruction and len(trial["families"])>8 and batch_ids.intersection(ids):
            questions.append(dict(item,reason="可按整批切法处理，也可单独核对。"))
            continue
        if family.get("alignments") or len(options)<2 or not any(
                term.startswith("R") and "=" in term for term in options[0]["assignments"][ids[0]]):
            questions.append(item)
            continue
        if attempts + min(len(options), MAX_TRIALS) > 3 * MAX_TRIALS or monotonic()-started > 12:
            questions.append(dict(item, reason="已到自动试算上限，请核对本类切法。"))
            continue
        request = DrawingComparison(**base, selections=selections, learned_ids=learned,
                                    instruction=instruction, family=focus)
        try:
            report = compare(request)
        except Stage1Conflict as exc:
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
            learned.extend(k for p in picks for k in p["ids"])
            continue
        passed = [t for t in report["trials"] if t["passed"]]
        if resolved is None:
            item["reason"] = "指令中的位点名无法与图上标注一一对应，请核对。"
        elif scoped:
            item["reason"] = "偏好涉及条件、例外或无法完整核对的片段，请分情况核对归属。"
        elif report["local_preview"] and instruction:
            item["reason"] = "有符合偏好的方案，但范围外扩或尚未核完，请确认。"
        elif report["note"]:
            item["reason"] = report["note"]
        questions.append(item)
        # Unknown natural language or a relevant prior lesson can benefit from
        # reasoning. Never upload complete structures or resolve a proven conflict.
        undecided = any("preference_match" not in t for t in passed)
        taught = any(key in confirmed for o in options for key in o["suggested_ids"])
        if (not scoped and resolved is not None and not follow_up and len(passed)>1
                and ((instruction and undecided) or (not instruction and taught and not report["skipped"]))):
            follow_up = focus

    shared = shared_questions(batch,previous,records,prior,history,decisions,trial,body,
                              questions,selections,started+12)
    if shared:
        grouped = {k for decision in shared for k in decision["ids"]}
        questions = [dict(q,ids=left) for q in questions if (left:=[k for k in q["ids"] if k not in grouped])]
    auto = set(trial["auto_ids"]) - held
    if auto or selections:
        request = DrawingPreview(**base, selections=selections, learned_ids=learned, instruction=instruction)
        if not plan:
            plan = trial_plan(batch, previous, records, prior, history, decisions, trial, request)
    summary = plan["summary"] if plan else {}
    alternatives = []
    if plan and summary["extra_count"] and not summary.get("blocked_reasons"):
        from markush.substituents.drawing.alternatives import scope_options
        alternatives = scope_options(batch,previous,records,prior,history,decisions,trial,request,plan)
    # Only a clean, unchanged proposal may skip the extra preview click.
    ready = (plan and not questions and not shared and not summary["extra_count"]
             and not summary.get("blocked_reasons") and not summary["risks"]
             and len(records) == summary["drawing_summary"]["applied"]
             and clean_stage1(plan["outcome"]))
    missing_site, refinements = None, []
    if (previous is None and body.expected_head is None and trial.get("pending")
            and not trial.get("network", {}).get("blocked")):
        from markush.substituents.matching.candidates import suggest_missing_site
        missing_site = suggest_missing_site(trial, records)
        if not missing_site:
            from markush.formulas.designs.chain_length import suggest_length
            missing_site = suggest_length(trial, records)
        if not missing_site and not getattr(body, "pins", None):
            from markush.formulas.designs.refinement import refinements as refine
            refinements = refine(trial, records)
    return dict(ready_plan=plan if ready else None, missing_site=missing_site, refinements=refinements,
                selections=selections, learned_ids=learned, questions=questions, shared=shared, question_count=len(questions)+len(shared),
                attempts=attempts, comparisons=comparisons, follow_up=follow_up,
                drawing_summary=summary.get("drawing_summary"), alternatives=alternatives,
                preflight={k:summary[k] for k in ("scope_complete","scope_lost","extra_count","risks",
                                                  "checks","blocked_reasons","lost","preference_review") if k in summary},
                elapsed_ms=round(1000*(monotonic()-started)))
