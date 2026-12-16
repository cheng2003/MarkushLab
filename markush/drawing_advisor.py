"""Compare current drawing choices in memory, without first saving an incomplete revision."""
from collections import defaultdict

from fastapi import HTTPException

from .chain_tools import CutEvidence, POSITION_LABELS, _description, _signature
from .chemistry import split_linked_r_values
from .contracts import DrawingChoice
from .cut_preferences import check_preference
from .stage1_candidates import MAX_ROW_CHOICES
from .stage1_decisions import check_plan_locks
from .stage1_drawing import _choices, history_protection, make_plan
from .stage1_names import naming_issues


def _menu(trial, focus):
    if focus is None:
        return [(p["id"],p["options_by_id"]) for p in trial["position_choices"]]
    family = next((f for f in trial["families"] if f["key"]==focus), None)
    if not family or family.get("alignments"):
        raise HTTPException(409, "请先人工核对骨架位置，或重新选择本次试算中的类别。")
    return [(o["key"], {k:o["key"] for k in family["ids"]}) for o in family["options"]]


class DrawingTools(CutEvidence):
    """Only compare the same set of untouched rows. Keep the user's other choices fixed."""

    fixed_menu = True
    skipped = 0

    def __init__(self, batch, previous, records, prior, history, decisions, trial, body):
        self.batch, self.previous, self.records, self.prior = batch, previous, records, prior
        self.history, self.decisions, self.drawing, self.body = history, decisions, trial, body
        self.positions = body.family is None
        self.labels, self.members, self.variants = {}, {}, {}
        _,manual,excluded,undo = _choices(trial,body,allow_empty=True)
        held = set(body.held_ids)
        if len(held)!=len(body.held_ids) or not held <= {k for f in trial["families"] for k in f["ids"]}:
            raise HTTPException(409, "保留的编号重复或不属于本次候选，请重新试算。")
        frozen = set(manual) | held | excluded | undo | set(trial["undoable_ids"])
        frozen.update(trial["excluded_ids"])
        menu = _menu(trial,body.family)
        if not 2<=len(menu)<=MAX_ROW_CHOICES:
            raise HTTPException(409, "请选择至少有两种完整切法且未超过搜索上限的类别，或核对可用的位置规则。")
        rows = set.intersection(*(set(mapping) for _,mapping in menu)) - frozen
        if not rows:
            raise HTTPException(409, "没有可供比较的未选择编号，已选取值及例外保持不变。")
        options = {k:(f["key"],{o["key"]:o["assignments"][k] for o in f["options"]})
                   for f in trial["families"] for k in f["ids"] if k in rows}
        self.target = dict(assignments=options)
        # A changed but unsaved selection is protected, not a new positive lesson.
        _,taught = history_protection({**trial,"assignments":manual},history)
        self._examples = [split_linked_r_values(manual[k])[0] for k in taught]
        unchanged, layouts = {}, {}
        for i,(ref,mapping) in enumerate(menu,1):
            code, additions, members = f"P{i}", defaultdict(list), []
            for key,(family,choices) in options.items():
                option = mapping[key]
                parts = choices[option]
                values, ordinary = split_linked_r_values(parts)
                # A cut preference cannot resolve an unrelated X or scaffold placement.
                sites = tuple(values)
                if (not values or unchanged.setdefault(key,sorted(ordinary))!=sorted(ordinary)
                        or layouts.setdefault(key,sites)!=sites):
                    raise HTTPException(409, "切法涉及不同骨架或原子变量，请逐类确认归属。")
                additions[family,option].append(key)
                members.append(dict(code=code, ids=[key], sites=sites, cut=tuple(values.values())))
            first = members[0]
            self.members[code] = members
            if self.positions:
                label = POSITION_LABELS[ref]
            else:
                labels = trial.get("site_labels", {})
                label, _ = _description([labels.get(k,k) for k in first["sites"]],tuple(map(_signature,first["cut"])))
            self.labels[code] = dict(label=label, reason=f"适用于 {len(members)} 条未选择的编号")
            picks = [DrawingChoice(family=f,option=o,ids=ids) for (f,o),ids in additions.items()]
            self.variants[code] = (ref, picks)

    def shortlist(self, instruction, limit, expired):
        # Keep original candidate IDs as cache keys. Screen every row in each option
        # before allocating the smaller budget of whole-document calculations.
        codes = list(self.members)
        if len(codes) <= limit or not instruction:
            return codes[:limit], set()
        matches, unknown, conflicts = [], [], []
        for code in codes:
            if expired():
                break
            _, picks = self.variants[code]
            assignments = {k:self.target["assignments"][k][1][p.option] for p in picks for k in p.ids}
            valid, _ = check_preference(instruction, self.drawing["core"],
                                        dict(assignments=assignments, classes=[self.labels[code]]))
            (matches if valid else conflicts if valid is False else unknown).append(code)
        return (matches + unknown + conflicts)[:limit], set(conflicts)

    def trial(self, order, source):
        code, = order
        ref, picks = self.variants[code]
        # The cache stores only neutral evidence. Apply the current preference after retrieval.
        request = self.body.model_copy(update={"selections":[*self.body.selections,*picks], "instruction":""})
        plan = make_plan(self.batch,self.previous,self.records,self.prior,self.history,self.drawing,request)
        if self.decisions:
            check_plan_locks(self.previous,plan,self.decisions)
        summary, outcome = plan["summary"], plan["outcome"]
        chosen = {key:plan_group["assignments"][key] for plan_group in plan["rules"]["groups"]
                  for key in self.target["assignments"].keys() & plan_group["assignments"].keys()}
        scope = outcome["draft_scope"]
        invalid = (summary.get("blocked_reasons") or summary["lost"] or summary["scope_lost"]
                   or naming_issues(plan["rules"]) or outcome["claim_issues"] or not summary["checks"]["fragments"]
                   or chosen.keys()!=self.target["assignments"].keys()
                   or chosen.keys() & set(scope["missing_ids"])
                   or any(issue.get("id") in chosen for issue in outcome["validation"]["issues"]))
        result = dict(can_apply=not invalid, after=summary["after"],total=len(self.records),
                      remaining=len(self.records)-summary["after"],extra_count=scope["extra_count"],
                      scope_complete=scope["complete"],withheld_ids=[])
        return dict(assignments=chosen, recommendations=self.members[code], repair_preview=result,
                    classes=[self.labels[code]], choice=ref, picks=[p.model_dump() for p in picks])
