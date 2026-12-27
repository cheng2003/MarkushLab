"""Find auditable, cross-family boundary decisions without treating row similarity as proof."""
from collections import defaultdict
from itertools import chain
from time import monotonic

from markush.revisions.changes import Stage1Conflict

from markush.chemistry import molecule, split_linked_r_values
from markush.contracts import DrawingPreview
from markush.substituents.matching.cut_preferences import check_preference
from markush.substituents.matching.cut_rules import atoms, crossing, trace
from markush.linked_r_batch import linked_r_chain, chain_sites
from .catalog import trial_plan
from .swaps import swap_members
from markush.revisions.validation import verified_cut_plan


MAX_OPTION_CHECKS = 600


# We compare both sides of one chemically identifiable atom. A repeated
# matching atom or multiple ways of assigning a side leaves that row separate.
_BOUNDARIES = {
    "酰胺或磺酰胺氮": ("酰胺氮","磺酰胺氮"),
    "胺氮": ("胺氮",),
    "醚氧": ("醚氧",),
}


def _cuts(trial, family, key, sites, instruction=""):
    evidence = defaultdict(lambda: defaultdict(list))
    common = set(_BOUNDARIES)
    context = None
    for option in family["options"]:
        parts = option["assignments"][key]
        linked, ordinary = split_linked_r_values(parts)
        fixed = tuple(sorted(ordinary))
        if set(linked) != set(sites) or (context is not None and fixed!=context):
            return {}
        context = fixed
        if instruction:
            matches, _ = check_preference(instruction,trial["core"],dict(classes=[family],assignments={key:parts}),
                                          atom_choices=trial.get("atom_choices"))
            if matches is None:
                return {}
            if not matches:
                continue
        mol, owned = trace(trial["core"], parts, sites, trial.get("atom_choices"))
        chain = set().union(*owned.values())
        bonds = {(a,b):crossing(mol,owned[a],owned[b]) for a,b in zip(sites,sites[1:])}
        for name, queries in _BOUNDARIES.items():
            points = set().union(*(atoms(mol,q) for q in queries)) & chain
            if len(points)!=1:
                common.discard(name)
                continue
            idx, = points
            # Do not transfer across a substituted branch or a charged centre.
            anchor = mol.GetAtomWithIdx(idx)
            if anchor.GetFormalCharge() or sum(n.GetAtomicNum()>1 for n in anchor.GetNeighbors()) != 2:
                common.discard(name)
                continue
            for pair,bond in bonds.items():
                if bond and idx in bond:
                    side = "inside" if idx==bond[0] else "outside"
                    rest = tuple((s,linked[s]) for s in sites if s not in pair)
                    evidence[name,pair][side].append((option["key"],rest))
    # A shared switch may move just the designated boundary. All other
    # segments of that row must coincide for both proposed orientations.
    return {(name,pair,context):{side:lst[0][0] for side,lst in sides.items()}
            for (name,pair),sides in evidence.items() if name in common and len(sides)==2
            and all(len(v)==1 for v in sides.values()) and sides["inside"][0][1]==sides["outside"][0][1]}


def _members(trial, pending, lessons, deadline, instruction=""):
    edges = linked_r_chain(molecule(trial["core"]))
    if not edges or (len(edges)>1 and not instruction):
        return
    sites = chain_sites(edges)
    eligible = set(trial.get("cut_ids",())) - set(trial["excluded_ids"])
    found = defaultdict(dict)
    scanned = 0
    for f in trial["families"]:
        if f.get("alignments"):
            continue
        for key in f["ids"]:
            if key not in eligible or (key not in pending and key not in lessons):
                continue
            scanned += len(f["options"])
            if scanned>600 or monotonic()>=deadline:
                return  # incomplete evidence must not conceal conflicting lessons
            try:
                choices = _cuts(trial,f,key,sites,instruction)
            except (RuntimeError,ValueError):
                continue
            for label, sides in choices.items():
                found[label][key] = (f["key"],sides)
    for (name, pair, _), items in sorted(found.items(), key=lambda kv:-len(kv[1])):
        active = [k for k in items if k in pending]
        taught = [k for k in items if k in lessons]
        if active and (taught or len({items[k][0] for k in active})>1):
            yield name, pair, items, active, taught, "cut"


def shared_questions(batch, previous, records, prior, history, decisions, trial, request,
                     questions, initial, deadline):
    """An independent preview per side; no editing, no majority vote and no implicit acceptance."""
    pending = {k for q in questions for k in q["ids"]}
    if not pending:
        return []
    from .ownership import confirmed_lessons
    lessons = confirmed_lessons(trial, initial, history, deadline=deadline)
    instruction = request.instruction.strip()
    shared, consumed = [], set()
    cuts = _members(trial,pending,lessons,deadline,instruction)
    swaps = ()
    if not (instruction or previous or request.expected_head or initial or history or decisions):
        swaps = swap_members(trial,pending,deadline,MAX_OPTION_CHECKS)
    for name,sites,items,active,taught,kind in chain(cuts,swaps):
        if monotonic()>=deadline or len(shared)>=3:
            break
        if kind == "swap":
            # Two different fragments can each be shared. Verify the second rule
            # afresh on its remaining rows, never offer a second pick for a row.
            active = [k for k in active if k not in consumed]
            if len({items[k][0] for k in active}) < 2:
                continue
        elif set(active)&consumed:
            continue
        labels = [trial["site_labels"][s] for s in sites]
        votes = {next((s for s,v in items[k][1].items() if v==lessons[k]), None) for k in taught}
        suggested = next(iter(votes)) if len(votes)==1 else None
        choices = []
        for side, label in zip(("inside","outside"),labels,strict=True):
            if kind == "swap" and monotonic() >= deadline:
                break
            groups = defaultdict(list)
            for k in active:
                family, mapping = items[k]
                groups[family,mapping[side]].append(k)
            picks = [dict(family=f, option=o, ids=ids) for (f,o),ids in groups.items()]
            try:
                body = DrawingPreview(job_id=request.job_id,expected_head=request.expected_head,
                                      excluded_ids=trial["excluded_ids"],selections=initial+picks,
                                      learned_ids=active if kind == "swap" else [], instruction=instruction)
                plan = trial_plan(batch, previous, records, prior, history, decisions, trial, body)
                summary = plan["summary"]
                if kind == "swap" and not summary["scope_complete"]:
                    break
                if summary.get("preference_review") or not verified_cut_plan(plan,active):
                    break
                choices.append(dict(key=side, label=label, picks=picks, after=summary["after"],
                                    scope_complete=summary["scope_complete"], extra_count=summary["extra_count"]))
            except (Stage1Conflict,ValueError,RuntimeError):
                break
        if len(choices)==2:
            shared.append(dict(atom=name,ids=active,choices=choices,taught=taught,suggested=suggested,
                               conflict=bool(taught and not suggested),families=sorted({items[k][0] for k in active})))
            if kind == "swap":
                shared[-1]["kind"] = kind
            consumed.update(active)
    return shared


def measure_options(trial, eligible, deadline, *, limit=MAX_OPTION_CHECKS):
    """Measure whole option sets or abstain. Never prove uniqueness from a shortlist."""
    from markush.substituents.matching.cut_rules import segment_facts

    # Count complete menus before any RDKit rebuild. A partial pass can never
    # establish uniqueness and used to burn the whole budget on large drawings.
    menus = [(f, [k for k in f["ids"] if k in eligible]) for f in trial["families"]
             if not f.get("alignments") and len(f["options"]) >= 2]
    if sum(len(f["options"]) * len(ids) for f, ids in menus) > limit:
        return {}
    rows, measured = {}, {}
    for family, ids in menus:
        options = family["options"]
        for key in ids:
            candidates, layout = {}, None
            for option in options:
                if monotonic() >= deadline:
                    return {}
                parts = option["assignments"][key]
                linked, ordinary = split_linked_r_values(parts)
                context = (set(linked), sorted(ordinary))
                if not linked or (layout is not None and layout != context):
                    break
                layout = context
                try:
                    signature = tuple(parts)
                    if signature not in measured:
                        measured[signature] = segment_facts(trial["core"], parts, trial.get("atom_choices"))
                    facts = measured[signature]
                except (ValueError, RuntimeError):
                    break
                if facts.keys() != linked.keys():
                    break
                candidates[option["key"]] = facts
            else:
                rows[key] = family["key"], candidates
    return rows


def fact_vocabulary(rows):
    """Only offer words witnessed in at least one option of *every* eligible row."""
    vocabulary = None
    for _, candidates in rows.values():
        present = defaultdict(set)
        for facts in candidates.values():
            for site, values in facts.items():
                present[site].update(v for v in values if not v.startswith(("重原子数", "碳数")))
        if vocabulary is None:
            vocabulary = present
        else:
            for site in vocabulary:
                vocabulary[site].intersection_update(present.get(site, ()))
    return {k:sorted(v) for k,v in sorted((vocabulary or {}).items()) if v}


def match_options(rows, conditions):
    """Positive conjunctions, independently applied to each complete row."""
    matches = defaultdict(list)
    distinctions = defaultdict(set)
    ties = missing = 0
    for key, (family, candidates) in rows.items():
        valid = [option for option, facts in candidates.items()
                 if all(site in facts and facts[site].issuperset(features)
                        for site,features in conditions.items())]
        if len(valid) == 1:
            matches[family,valid[0]].append(key)
        elif not valid:
            missing += 1
        else:
            ties += 1
            for site in candidates[valid[0]]:
                values = [candidates[o][site] for o in valid]
                distinctions[site].update(frozenset.union(*values) - frozenset.intersection(*values))
    picks = [dict(family=f, option=o, ids=ids) for (f,o),ids in matches.items()]
    feedback = dict(unique=sum(len(p["ids"]) for p in picks), ambiguous=ties, unmatched=missing,
                    distinguish={k:sorted(v) for k,v in distinctions.items() if v})
    return picks, feedback


def repairable_conditions(rows, conditions):
    """Terms common to every row after changing exactly one impossible site."""
    alternatives = None
    for _, options in rows.values():
        valid = defaultdict(set)
        for facts in options.values():
            missing = [s for s, required in conditions.items() if not required <= facts.get(s, set())]
            if not missing:
                return {}  # even one conforming row rules out relaxing the original terms
            if len(missing) == 1:
                site, = missing
                valid[site].update(facts.get(site, ()))
        if alternatives is None:
            alternatives = valid
        else:
            for site in alternatives:
                alternatives[site].intersection_update(valid.get(site, ()))
        if not any(alternatives.values()):
            return {}
    return {site:words for site, words in (alternatives or {}).items() if words}


def teaching_conditions(rows, examples):
    """A transferable boundary must distinguish every example independently, with no majority vote."""
    if not examples or not examples.keys() <= rows.keys():
        return {}
    common = context = None
    for key, selected in examples.items():
        _, options = rows[key]
        facts = options[selected]
        boundaries = {(site, word) for site, values in facts.items() for word in values
                      if word.startswith(("从", "到", "仅")) or word in ("氢", "单键直连")}
        # Equal endpoint atoms alone do not prove the interior is a
        # hydrocarbon. Preserve the whole straight linker where present.
        boundaries.update((s,"直链亚烷基") for s,values in facts.items()
                          if {"直链亚烷基","从亚甲基起","到亚甲基止"} <= values)
        unique = {(site, word) for site, word in boundaries
                  if all(word not in other[site] for code, other in options.items() if code != selected)}
        common = unique if common is None else common & unique
        # A single distinguishing fragment (e.g. the middle two carbons)
        # does not establish the adjacent cuts. Preserve their roles as well.
        context = boundaries if context is None else context & boundaries
        if not common or {site for site, _ in context} != facts.keys():
            return {}
    rules = defaultdict(set)
    for site, word in context:
        rules[site].add(word)
    return rules


def teaching_picks(rows, examples, eligible, conditions, positions):
    """A change of length needs independent evidence from the other sites.
    The original example and the new row must both have unique anchors."""
    links = [s for s,v in conditions.items() if "直链亚烷基" in v]
    site = links[0] if len(links)==1 else None
    anchors, lengths = {}, set()
    if site:
        others = {s:v for s,v in conditions.items() if s!=site}
        picks, _ = match_options(rows, others)
        anchors = {k:p["option"] for p in picks for k in p["ids"]}
        lengths = {v for k,o in examples.items() for v in rows[k][1][o][site] if v.startswith("碳数")}
    allow = site and examples.items() <= anchors.items()
    rule = dict(conditions)
    if allow:
        rule[site] = {w for w in conditions[site] if not w.startswith("仅")}
    picks, _ = match_options({k:r for k,r in rows.items() if k in eligible}, rule)
    varied = False
    for pick in picks:
        keep = []
        for key in pick["ids"]:
            option = pick["option"]
            if any(key in pos and pos[key]!=option for pos in positions):
                continue
            if site and not lengths.intersection(rows[key][1][option][site]):
                if not allow or anchors.get(key)!=option:
                    continue
                varied = True
            keep.append(key)
        pick["ids"] = keep
    return [p for p in picks if p["ids"]], rule if varied else conditions, site if varied else None
