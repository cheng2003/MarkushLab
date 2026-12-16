"""Compare current drawing choices in memory, without first saving an incomplete revision."""
from collections import defaultdict

from .stage1_changes import Stage1Conflict

from .chain_tools import CutEvidence, POSITION_LABELS, describe_cut, cut_signature
from .chemistry import split_linked_r_values
from .contracts import DrawingChoice
from .cut_preferences import check_preference
from .stage1_candidates import MAX_ROW_CHOICES
from .stage1_decisions import check_plan_locks
from .stage1_drawing import resolve_choices, history_protection, make_plan
from .drawing_rules import verified_cut_plan


def _menu(trial, focus):
    if focus is None:
        return [(p["id"],p["options_by_id"]) for p in trial["position_choices"]]
    family = next((f for f in trial["families"] if f["key"]==focus), None)
    if not family or family.get("alignments"):
        raise Stage1Conflict("请先人工核对骨架位置，或重新选择本次试算中的类别。")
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
        _,manual,excluded,undo = resolve_choices(trial,body,allow_empty=True)
        held = set(body.held_ids)
        if len(held)!=len(body.held_ids) or not held <= {k for f in trial["families"] for k in f["ids"]}:
            raise Stage1Conflict("保留的编号重复或不属于本次候选，请重新试算。")
        frozen = set(manual) | held | excluded | undo | set(trial["undoable_ids"])
        frozen.update(trial["excluded_ids"])
        menu = _menu(trial,body.family)
        if not 2<=len(menu)<=MAX_ROW_CHOICES:
            raise Stage1Conflict("请选择至少有两种完整切法且未超过搜索上限的类别，或核对可用的位置规则。")
        rows = set.intersection(*(set(mapping) for _,mapping in menu)) - frozen
        if not rows:
            raise Stage1Conflict("没有可供比较的未选择编号，已选取值及例外保持不变。")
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
                    raise Stage1Conflict("切法涉及不同骨架或原子变量，请逐类确认归属。")
                additions[family,option].append(key)
                members.append(dict(code=code, ids=[key], sites=sites, cut=tuple(values.values())))
            first = members[0]
            self.members[code] = members
            if self.positions:
                label = POSITION_LABELS[ref]
            else:
                labels = trial.get("site_labels", {})
                label, _ = describe_cut([labels.get(k,k) for k in first["sites"]],tuple(map(cut_signature,first["cut"])))
            self.labels[code] = dict(label=label, reason=f"适用于 {len(members)} 条未选择的编号")
            picks = [DrawingChoice(family=f,option=o,ids=ids) for (f,o),ids in additions.items()]
            self.variants[code] = (ref, picks)

    def assignments(self, code):
        _, picks = self.variants[code]
        return {k:self.target["assignments"][k][1][p.option] for p in picks for k in p.ids}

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
            assignments = self.assignments(code)
            valid, _ = check_preference(instruction, self.drawing["core"],
                                        dict(assignments=assignments, classes=[self.labels[code]]),
                                        atom_choices=self.drawing.get("atom_choices"))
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
        invalid = chosen.keys()!=self.target["assignments"].keys() or not verified_cut_plan(plan,chosen)
        result = dict(can_apply=not invalid, after=summary["after"],total=len(self.records),
                      remaining=len(self.records)-summary["after"],extra_count=scope["extra_count"],
                      scope_complete=scope["complete"],withheld_ids=[])
        return dict(assignments=chosen, recommendations=self.members[code], repair_preview=result,
                    classes=[self.labels[code]], choice=ref, picks=[p.model_dump() for p in picks])


def combined_interpretation(tools, report, began):
    """Test the same proposed conditions locally. Never use one family's option ID in another."""
    from time import monotonic
    from .chain_advisor import BUDGET_SECONDS
    from .cut_preferences import verify_interpretation

    trial, request = tools.drawing, tools.body
    conditions = report["interpretation"]["conditions"]
    focus = report["trials"][report["interpretation"]["trial"]-1]
    if (not request.family or request.lock or report["skipped"] or not report["screening_complete"]
            or not all(t["passed"] for t in report["trials"])
            or any(t.get("preference_conflict") for t in report["trials"])):
        return None
    cuts = set(trial.get("cut_ids",[]))
    ids = set(focus["proposal"]["assignments"])
    if not ids <= cuts:
        return None
    end = min(began+BUDGET_SECONDS,monotonic()+3)
    picks = list(tools.variants[focus["order"][0]][1])
    for family in trial["families"]:
        if len(picks)>=12 or monotonic()>=end:
            break
        if (family["key"]==request.family or family.get("alignments")
                or not set(family["ids"]) <= cuts or len(family["options"])<2):
            continue
        try:
            other = DrawingTools(tools.batch,tools.previous,tools.records,tools.prior,tools.history,
                                 tools.decisions,trial,request.model_copy(update={"family":family["key"]}))
            candidates = []
            for code in other.members:
                if monotonic()>=end:
                    return None
                proposal = dict(classes=[other.labels[code]],assignments=other.assignments(code))
                if check_preference(request.instruction,trial["core"],proposal,
                                    atom_choices=trial.get("atom_choices"))[0] is not None:
                    break
                candidates.append(dict(trial=code,proposal=proposal,passed=True))
            else:
                match = verify_interpretation(conditions,trial["core"],candidates,request.instruction,
                                              atom_choices=trial.get("atom_choices"))["trial"]
                if match:
                    picks.extend(other.variants[match][1])
                    ids.update(other.assignments(match))
        except (Stage1Conflict, RuntimeError, ValueError):
            continue
    if len(picks)<2 or monotonic()>=end:
        return None
    try:
        combined = request.model_copy(update={"selections":[*request.selections,*picks]})
        plan = make_plan(tools.batch,tools.previous,tools.records,tools.prior,tools.history,trial,combined)
        if tools.decisions:
            check_plan_locks(tools.previous,plan,tools.decisions)
        if verified_cut_plan(plan,ids):
            s = plan["summary"]
            return dict(picks=[p.model_dump() for p in picks],ids=sorted(ids),after=s["after"],
                        extra_count=s["extra_count"],scope_complete=s["scope_complete"])
    except (Stage1Conflict,RuntimeError,ValueError):
        return None

