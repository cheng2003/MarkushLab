"""Compare current drawing choices in memory, without first saving an incomplete revision."""
from collections import defaultdict
from time import monotonic

from markush.revisions.changes import Stage1Conflict

from .chain_tools import CutEvidence, POSITION_LABELS, describe_cut, cut_signature
from markush.chemistry import split_linked_r_values
from markush.contracts import DrawingChoice
from markush.substituents.matching.cut_preferences import check_preference, preference_veto
from markush.substituents.matching.cut_rules import lesson_boundary
from markush.substituents.drawing.rules import (fact_vocabulary, match_options, measure_options, repairable_conditions,
                            teaching_conditions, teaching_picks)
from markush.substituents.matching.candidates import MAX_ROW_CHOICES
from markush.substituents.drawing.catalog import resolve_choices, trial_plan
from markush.substituents.drawing.ownership import confirmed_lessons
from markush.revisions.validation import trial_summary, verified_cut_plan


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
        self.selected = {key:p.option for p in body.selections for key in p.ids}
        held = set(body.held_ids)
        if len(held)!=len(body.held_ids) or not held <= {k for f in trial["families"] for k in f["ids"]}:
            raise Stage1Conflict("保留的编号重复或不属于本次候选，请重新试算。")
        frozen = set(manual) | held | excluded | undo | set(trial["undoable_ids"])
        frozen.update(trial["excluded_ids"])
        self.eligible = set(trial.get("cut_ids", ())) - frozen
        if body.interpret and body.instruction.strip():
            # A reviewed conventional cut may supply alternatives (direct or
            # terminal H). Never promote lone fallback cuts after search failure.
            self.eligible.update(set(trial.get("reviewed_cut_ids", ())) - frozen)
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
        active = [pick.model_dump() for pick in body.selections]
        taught = set(confirmed_lessons(trial, active, history))
        previous_ids = set(trial["undoable_ids"]) | set(trial["excluded_ids"])
        self._unconfirmed = (previous_ids & self.selected.keys()) - taught - set(body.manual_ids)
        self._examples = [split_linked_r_values(manual[k])[0] for k in taught.difference(body.manual_ids)]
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

    def compatible_positions(self):
        # resolve_choices already rejected duplicate, excluded and undone picks.
        # Held rows with no selection are neither examples nor new targets.
        return [p["options_by_id"] for p in self.drawing["position_choices"]
                if self.selected.items() <= p["options_by_id"].items()]

    def matches_position(self, proposal):
        # The comparator merges equivalent plans. Another position may have
        # produced the same remaining cuts while also explaining every example.
        picks = {k:p["option"] for p in proposal["picks"] for k in p["ids"]}
        return any(picks.items() <= rule.items() for rule in self.compatible_positions())

    def supports_teaching(self, proposal):
        """A coarse signature hit cannot authorize different cuts on other rows."""
        if self._unconfirmed or (self.body.manual_ids and not self.body.propagate):
            return False
        if self.positions:
            return bool(self.selected) and self.matches_position(proposal)
        verified = self.transfer()
        if not verified:
            return False
        accepted = {k:p["option"] for p in verified["picks"] for k in p["ids"]}
        return all(accepted.get(k) == p["option"] for p in proposal["picks"] for k in p["ids"])

    def transfer(self):
        """Generalize explicit examples within this drawing, never as a new positive lesson."""
        body, trial = self.body, self.drawing
        if (body.instruction.strip() or body.lock or body.undo_ids or self.positions or body.batches
                or body.position_pick or body.fragment_picks or body.learned_ids
                or (body.manual_ids and (not body.propagate or set(body.manual_ids) != self.selected.keys()))
                or self._unconfirmed
                or not body.selections or not self.eligible):
            return None
        examples = self.selected
        if (not examples.keys() <= set(trial.get("cut_ids", ()))
                or not set(trial["undoable_ids"]) <= examples.keys()):
            return None
        parts = {k:o["assignments"][k] for f in trial["families"] for o in f["options"]
                 for k in f["ids"] if k in examples and o["key"] == examples[k]}
        # Never infer preferences across changes of X or independent variables.
        context = {tuple(sorted(split_linked_r_values(value)[1])) for value in parts.values()}
        if len(context) != 1:
            return None
        eligible = {k for f in trial["families"] for k in f["ids"] if k in self.eligible
                    and tuple(sorted(split_linked_r_values(f["options"][0]["assignments"][k])[1])) in context}
        rows = measure_options(trial, eligible | examples.keys(), monotonic()+2, limit=300)
        conditions = teaching_conditions(rows, examples)
        if not conditions:
            return None
        picks, conditions, link = teaching_picks(rows, examples, eligible, conditions, self.compatible_positions())
        if not picks:
            return None
        # The same words can describe different chemical environments or
        # more than one occurrence of the same motif in a longer side chain.
        options = {(f["key"],o["key"]):o["assignments"] for f in trial["families"] for o in f["options"]}
        def boundary(values):
            try:
                return lesson_boundary(trial["core"], values, trial.get("atom_choices"))
            except (ValueError, RuntimeError):
                return None
        references = {boundary(parts[k]) for k in examples}
        if len(references)!=1 or None in references:
            return None
        for p in picks:
            assignments = options[p["family"],p["option"]]
            p["ids"] = [k for k in p["ids"] if boundary(assignments[k]) in references]
        proposal = self.checked_picks([DrawingChoice(**p) for p in picks if p["ids"]], examples=examples)
        if proposal:
            labels = trial["site_labels"]
            if link:
                proposal["variable_linker"] = labels[link]
            proposal.update(examples=sorted(examples),
                            conditions={labels[s]:sorted(conditions[s]) for s in sorted(conditions)})
        return proposal

    def rule_menu(self, deadline):
        if self.positions or self.body.lock or not self.eligible:
            return {}
        self.rows = measure_options(self.drawing, self.eligible, min(deadline, monotonic()+4))
        return fact_vocabulary(self.rows)

    def repairs(self, conditions, vocabulary, resolved):
        from markush.substituents.matching.cut_preferences import correction_terms
        return correction_terms(repairable_conditions(self.rows, conditions), vocabulary, resolved)

    def test_rule(self, conditions, deadline):
        picks, feedback = match_options(self.rows, conditions)
        # A conjunction that fails on a whole row may have misread an
        # optional substituent as mandatory. Do not endorse the survivors.
        if not picks or feedback["unmatched"] or monotonic() >= deadline:
            return None, feedback
        proposal = self.checked_picks([DrawingChoice(**p) for p in picks])
        if not proposal:
            feedback["blocked"] = True
        return proposal, feedback

    def _with_proposal(self, picks, **changes):
        # The simulated rows follow an explicit example or a comparison.
        # Preserve the existing confirmations without crediting the new rows to the user.
        return self.body.model_copy(update={
            "selections": [*self.body.selections, *picks],
            "learned_ids": [*self.body.learned_ids, *(key for pick in picks for key in pick.ids)],
            **changes,
        })

    def checked_picks(self, picks, *, examples=()):
        request = self._with_proposal(picks)
        ids = {key for p in picks for key in p.ids}
        if not ids <= self.eligible or not ids:
            return None
        try:
            # Unknown prose still needs confirmation. A proven contradiction is a veto.
            applied, *_ = resolve_choices(self.drawing, request)
            if preference_veto(request.instruction, self.drawing["core"],
                               dict(assignments=applied, classes=[self.drawing]),
                               atom_choices=self.drawing.get("atom_choices")):
                return None
            plan = trial_plan(self.batch, self.previous, self.records, self.prior, self.history,
                              self.decisions, self.drawing, request)
            if verified_cut_plan(plan, ids | set(examples)):
                s = plan["summary"]
                return dict(picks=[p.model_dump() for p in picks], ids=sorted(ids), after=s["after"],
                            extra_count=s["extra_count"], scope_complete=s["scope_complete"])
        except (Stage1Conflict, RuntimeError, ValueError):
            return None

    def trial(self, order, source):
        code, = order
        ref, picks = self.variants[code]
        # The cache stores only neutral evidence. Apply the current preference after retrieval.
        request = self._with_proposal(picks, instruction="")
        plan = trial_plan(self.batch, self.previous, self.records, self.prior, self.history,
                          self.decisions, self.drawing, request)
        chosen = {key:plan_group["assignments"][key] for plan_group in plan["rules"]["groups"]
                  for key in self.target["assignments"].keys() & plan_group["assignments"].keys()}
        valid = chosen.keys() == self.target["assignments"].keys() and verified_cut_plan(plan, chosen)
        result = trial_summary(plan["outcome"], len(self.records), valid)
        return dict(assignments=chosen, recommendations=self.members[code], repair_preview=result,
                    classes=[self.labels[code]], choice=ref, picks=[p.model_dump() for p in picks])


def combined_interpretation(tools, report, began):
    """Test the same proposed conditions locally. Never use one family's option ID in another."""
    from .chain_advisor import BUDGET_SECONDS
    from markush.substituents.matching.cut_preferences import verify_interpretation

    trial, request = tools.drawing, tools.body
    displayed = report["interpretation"]["conditions"]
    conditions = {key: displayed[name] for key, name in trial["site_labels"].items() if name in displayed}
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
                result = verify_interpretation(conditions,trial["core"],candidates,request.instruction,
                                               atom_choices=trial.get("atom_choices"))
                if result and (match := result["trial"]):
                    picks.extend(other.variants[match][1])
                    ids.update(other.assignments(match))
        except (Stage1Conflict, RuntimeError, ValueError):
            continue
    if len(picks)<2 or monotonic()>=end:
        return None
    return tools.checked_picks(picks)

