"""Reopen a deferred choice against its exact saved formula and original input lines."""
from collections import Counter

from fastapi import Depends, HTTPException
from pydantic import Field, StrictInt

from .assignment_trace import input_assignment_trace
from .contracts import DrawingChoice, DrawingPreview, Strict
from .stage1_decisions import decisions_for
from .stage1_drawing import (_eligible, _formula, catalog, drawing_context, drawing_key,
                             history_for, same_formula, trial_plan)
from .stage1_mutations import combo_key, term_key
from .storage import encode, fingerprint
from .workspace_advice import can_advise
from .workspace_agent import advise, features, guard
from .workspace_evidence import deferred_for
from .workspace_review import value_text


class Target(Strict):
    line: int = Field(ge=1, strict=True)
    group: str = Field(min_length=1, max_length=100)


class Choice(Target):
    action: str = Field(pattern=r"^[a-f0-9]{64}$")
    lines: list[StrictInt] = Field(min_length=1, max_length=1000)
    lock: bool = Field(False, strict=True)


def _choices(group, family, rows, revision, known):
    choices = {}
    for option in family["options"]:
        details, signature = [], []
        for row in rows:
            key = row["id"]
            parts = option["assignments"][key]
            single = {**group, "assignments": {key: parts}}
            trace = input_assignment_trace(row, {"groups": [single]})
            assignment, = trace["assignments"]
            if trace["status"] != "rebuilt" or assignment["missing_sites"]:
                break
            terms = sorted(assignment["terms"], key=lambda t: t["slots"])
            for term in terms:
                term.update(known=known[term_key(term["term"])], text=value_text(term))
                if term["kind"] == "fragment":
                    term["features"] = features(term["value"])
                if term.get("alignment") != "unique":
                    term["atom_indices"] = term["attachment_atoms"] = []
            details.append(dict(id=key, line=row["line"], terms=terms))
            signature.append([row["line"], key, row["key"], combo_key(parts)])
        else:
            action = fingerprint(encode([revision, group["name"], drawing_key(group), signature]))
            choices[action] = (option["key"], details)
    return choices


def _facts(choices, line):
    result = []
    for action, (_, details) in choices.items():
        focus = next(row for row in details if row["line"] == line)
        slots = [dict(slots=t["slots"], kind=t["kind"], known=t["known"], **t.get("features", {}))
                 for t in focus["terms"]]
        scopes = {"one": 1}
        if 1 < len(details) <= 1000:
            scopes["family"] = len(details)
        result.append(dict(id=action, facts=dict(positions=sorted(slots, key=lambda s: s["slots"])), scopes=scopes))
    return result


def install_assignments(api, edits, current):
    path = "/api/projects/{project}/revisions/{revision}/workspace/assignments"

    def context(project, revision, body, user):
        source, rules, records, prior, _ = edits.snapshot(project, revision, user)
        if source.reviewed_at:
            raise HTTPException(409, "已审核的版本请先创建可编辑副本。")
        with edits.store.connection() as db:
            history = history_for(db, revision)
            decisions = decisions_for(db, revision)
            deferred = deferred_for(db, project, rules["batch_id"], revision)
        group = next((g for g in rules["groups"] if g["name"] == body.group and _eligible(g)), None)
        if not group or sum(_eligible(g) and same_formula(g, group) for g in rules["groups"]) != 1:
            raise HTTPException(409, "通式未能唯一定位，请从对应母核重新试算。")
        signature = drawing_key(group)
        blocked = set(drawing_context(rules, decisions, history)["protected"])
        blocked.update(k for g in rules["groups"] for k in g["assignments"])
        rows = {}
        for r in records:
            entry = deferred.get(r["id"], {})
            if (not r["problems"] and r["id"] not in blocked and entry.get("line") == r["line"]
                    and entry.get("disposition") == "undecided"
                    and entry.get("formula") in (signature, None)):
                rows[r["id"]] = r
        key = next((k for k, r in rows.items() if r["line"] == body.line), None)
        if not key:
            raise HTTPException(409, "请选择当前通式下尚未确认且未锁定的原始行。")
        trial = catalog(dict(formula=_formula(group), records=list(rows.values()), history=history,
                             protected=[], check_cut_preference=True))
        family = next((f for f in trial["families"] if key in f["ids"]), None)
        if not family or set(family["ids"]).intersection(trial["excluded_ids"]):
            raise HTTPException(409, "原候选未能复现，请回到通式设计重新试算。")
        eligible = [rows[k] for k in family["ids"]]
        verified = set(prior["verified_ids"])
        known = Counter(t for k, parts in group["assignments"].items() if k in verified
                        for t in set(map(term_key, parts)))
        choices = _choices(group, family, eligible, revision, known)
        if not choices:
            raise HTTPException(409, "没有完整还原的候选，请重新试算。")
        # Do not pick up automatic matches, exclusions or decisions for unrelated input lines.
        protected = [r["id"] for r in records if r["id"] not in family["ids"]]
        trial.update(families=[family], auto={}, auto_ids=[], protected_ids=protected,
                     undoable_ids=[], excluded_ids=[], pending=[])
        return source, rules, records, prior, history, decisions, trial, family, choices

    @api.post(path)
    def compare(project: str, revision: str, body: Target, user=Depends(current)):
        *_, trial, family, choices = context(project, revision, body, user)
        return dict(core=trial["core"], reason=family["reason"], agent=can_advise("assignments"),
                    choices=[dict(id=k, rows=v[1]) for k, v in choices.items()])

    @api.post(path+"/advise")
    def suggest(project: str, revision: str, body: Target, user=Depends(current)):
        source, *_, choices = context(project, revision, body, user)
        return advise(_facts(choices, body.line), guard(edits, project, revision, user, source), feature="assignments",
                      task="比较同一分子的多种变量归属")

    @api.post(path+"/preview")
    def preview(project: str, revision: str, body: Choice, user=Depends(current)):
        source, rules, records, prior, history, decisions, trial, family, choices = context(project, revision, body, user)
        if body.action not in choices:
            raise HTTPException(409, "候选已变化，请重新比较。")
        option, rows = choices[body.action]
        selected = set(body.lines)
        ids = [r["id"] for r in rows if r["line"] in selected]
        if body.line not in selected or len(ids) != len(body.lines):
            raise ValueError("请选择当前行及同一类中不重复的编号。")
        request = DrawingPreview(job_id="workspace", expected_head=revision, lock=body.lock,
                                 selections=[DrawingChoice(family=family["key"], option=option, ids=ids)])
        plan = trial_plan(rules["batch_id"], rules, records, prior, history, decisions, trial, request)
        if plan["summary"]["lost"] or set(plan["summary"]["applied_ids"]) != set(ids):
            raise HTTPException(409, "原有归属受影响，请重新比较。")
        plan["rules"]["reason"] = "人工确认待定取代基归属，共 %d 条" % len(ids)
        owner = edits.commits.owner(project, revision, user, "changes")
        return edits.commits.put(owner, source, "revision.workspace_assignment", {"strict": plan})
