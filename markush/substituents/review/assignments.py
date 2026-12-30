"""Reopen a deferred choice against its exact saved formula and original input lines."""
from markush.errors import InvalidInput
from collections import Counter

from fastapi import Depends, HTTPException
from pydantic import Field, StrictInt

from .assignment_trace import input_assignment_trace
from markush.chemistry import molecule
from markush.contracts import DrawingChoice, DrawingPreview, Strict
from markush.revisions.decisions import decisions_for
from markush.substituents.drawing.catalog import (_eligible, _formula, catalog, drawing_context, drawing_key,
                             history_for, same_formula, trial_plan)
from markush.revisions.mutations import combo_key, term_key
from markush.storage import encode, fingerprint
from markush.workspace_advice import can_advise
from markush.agents.design_advice import advise, features, guard
from .deferred import current_exceptions, deferred_for
from .handlers import value_text
from markush.substituents.skeletal import term_label


class Target(Strict):
    line: int = Field(ge=1, strict=True)
    group: str = Field(min_length=1, max_length=100)


class RowAction(Target):
    operation: str = Field(pattern=r"^(swap|excluded|undo)$")
    pair: list[StrictInt] = Field(default_factory=list, max_length=2)


class Choice(Target):
    action: str = Field(pattern=r"^[a-f0-9]{64}$")
    lines: list[StrictInt] = Field(min_length=1, max_length=1000)
    lock: bool = Field(False, strict=True)


def _choices(group, family, rows, revision, known):
    core = molecule(group["core"])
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
                term["known"] = known[term_key(term["term"])]
                term["text"] = term_label(term["term"], core) if term["kind"] == "fragment" else value_text(term)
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
                             protected=[], pins=group.get("pins"), check_cut_preference=True),
                        keep_equivalent_choices=True, review_saved=True)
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

    @api.post(path+"/row-preview")
    def row_preview(project: str, revision: str, body: RowAction, user=Depends(current)):
        from markush.substituents.matching.site_equivalence import _projected, _rank, exchange_targets, free_permutations
        source, rules, records, prior, _ = edits.snapshot(project, revision, user)
        if source.reviewed_at:
            raise HTTPException(409, "已审核的版本请先创建可编辑副本。")
        with edits.store.connection() as db:
            history = history_for(db, revision)
            decisions = decisions_for(db, revision)
            deferred = deferred_for(db, project, rules["batch_id"], revision)
        row = next((r for r in records if r["line"] == body.line and not r["problems"]), None)
        group = next((g for g in rules["groups"] if g["name"] == body.group), None)
        if (not row or not group or not _eligible(group) or group.get("attachment") or group.get("positions")
                or sum(same_formula(g, group) for g in rules["groups"]) != 1
                or row["id"] in drawing_context(rules, decisions, history)["protected"]):
            raise HTTPException(409, "该行有保护设置或无法唯一定位通式，请核对当前版本。")
        key = row["id"]
        existing = group["assignments"].get(key)
        entry = current_exceptions(deferred, history, rules, [row]).get(key, {})
        swap = body.operation == "swap"
        if swap:
            maps = free_permutations(group)
            target = exchange_targets(group, existing, maps, include_closures=True).get(tuple(body.pair)) if existing else None
            if not target or key not in prior["verified_ids"] or not _projected(row, group, existing):
                raise HTTPException(409, "只能交换已还原且不受限制的同原子取代基或成环连接端。")
        elif (body.pair or any(key in g["assignments"] for g in rules["groups"])
              or entry.get("line") != row["line"] or entry.get("formula") != drawing_key(group)
              or entry.get("disposition") != body.operation):
            raise HTTPException(409, "此行的排除或撤回记录已变化，请刷新核对表。")
        trial = catalog(dict(formula=_formula(group), records=[row], history=history, protected=[],
                             pins=group.get("pins"), expected_head=revision if swap else None,
                             matching_assignments={key: existing} if swap else None),
                        keep_equivalent_choices=swap, swap_pair=body.pair if swap else (), review_saved=True)
        trial["protected_ids"] = [r["id"] for r in records if r["id"] != key]
        selections = []
        if swap:
            opts = [(f, o, o["assignments"][key]) for f in trial["families"] for o in f["options"]
                    if key in o["assignments"]]
            matches = [(f, o, parts) for f, o, parts in opts if combo_key(parts) == target]
            if (len(matches) != 1 or not any(combo_key(p) == combo_key(existing) for _, _, p in opts)
                    or not _projected(row, group, matches[0][2])):
                raise HTTPException(409, "无法同时复现原取值与交换后的取值，已保留原分配。")
            family, choice, parts = matches[0]
            selections.append(DrawingChoice(family=family["key"], option=choice["key"], ids=[key]))
            label = "交换 R%d、R%d" % tuple(body.pair)
            if _rank(parts, maps) < _rank(existing, maps):
                label += "（恢复默认顺序）"
        else:
            if (key in trial["excluded_ids"]) != (body.operation == "excluded"):
                raise HTTPException(409, "排除记录与当前图不一致，请从通式设计重新预览。")
            label = "取消排除" if body.operation == "excluded" else "撤回后重新匹配"
        request = DrawingPreview(job_id="workspace", expected_head=revision, selections=selections, excluded_ids=[],
                                 manual_ids=[key] if swap else [])
        plan = trial_plan(rules["batch_id"], rules, records, prior, history, decisions, trial, request,
                          rematch=body.operation == "undo")
        if body.operation == "undo":
            from .recovery import evidence
            with edits.store.connection() as db:
                events = evidence(db, project, revision, rules, records, history)["exceptions"]
            plan["recovery"] = {"closed": [e["token"] for e in events if e["line"] == body.line
                                           and e["target"] == group["name"] and e["disposition"] == "undo"]}
        summary = plan["summary"]
        applied = set(summary["applied_ids"])
        if summary["lost"] or applied - {key} or (swap and applied != {key}):
            raise HTTPException(409, "有其他编号受影响，请重新核对。")
        if not applied:
            label += " · " + ("有多个选择，保存后请确认切法" if trial["families"] else "本次仍未匹配")
        plan["rules"]["reason"] = f"{key} · {label}"
        owner = edits.commits.owner(project, revision, user, "changes")
        ticket = edits.commits.put(owner, source, "revision.workspace_assignment", {"strict": plan})
        return dict(ticket, explanation=label)

    @api.post(path+"/preview")
    def preview(project: str, revision: str, body: Choice, user=Depends(current)):
        source, rules, records, prior, history, decisions, trial, family, choices = context(project, revision, body, user)
        if body.action not in choices:
            raise HTTPException(409, "候选已变化，请重新比较。")
        option, rows = choices[body.action]
        selected = set(body.lines)
        ids = [r["id"] for r in rows if r["line"] in selected]
        if body.line not in selected or len(ids) != len(body.lines):
            raise InvalidInput("请选择当前行及同一类中不重复的编号。")
        primary = next(r["id"] for r in rows if r["line"] == body.line)
        request = DrawingPreview(job_id="workspace", expected_head=revision, lock=body.lock,
                                 manual_ids=[primary], learned_ids=[key for key in ids if key != primary],
                                 selections=[DrawingChoice(family=family["key"], option=option, ids=ids)])
        plan = trial_plan(rules["batch_id"], rules, records, prior, history, decisions, trial, request)
        if plan["summary"]["lost"] or set(plan["summary"]["applied_ids"]) != set(ids):
            raise HTTPException(409, "原有归属受影响，请重新比较。")
        for key in request.learned_ids:
            batch_source = "按核对页同类归属批量调整"
            plan["teaching"][key]["batch_source"] = batch_source
            plan["summary"]["drawing_summary"]["batch_sources"][key] = batch_source
        plan["rules"]["reason"] = f"核对 {primary} 的待定取代基归属，共处理 {len(ids)} 条"
        owner = edits.commits.owner(project, revision, user, "changes")
        return edits.commits.put(owner, source, "revision.workspace_assignment", {"strict": plan})
