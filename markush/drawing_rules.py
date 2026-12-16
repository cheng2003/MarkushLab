"""Find auditable, cross-family boundary decisions without treating row similarity as proof."""
from collections import defaultdict
from time import monotonic

from .stage1_changes import Stage1Conflict

from .chemistry import molecule, split_linked_r_values
from .contracts import DrawingPreview
from .cut_preferences import check_preference
from .cut_rules import atoms, crossing, trace
from .linked_r_batch import linked_r_chain, chain_sites
from .stage1_drawing import make_plan
from .stage1_decisions import check_plan_locks
from .stage1_names import naming_issues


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
            yield name, pair, items, active, taught


def verified_cut_plan(plan, ids):
    """Same whole-draft requirements for a single trial or a cross-family proposal."""
    summary, out = plan["summary"], plan["outcome"]
    ids = set(ids)
    return (bool(ids) and ids <= set(summary["applied_ids"])
            and not (summary.get("blocked_reasons") or summary["lost"] or summary["scope_lost"]
                     or naming_issues(plan["rules"]) or out["claim_issues"]
                     or not summary["checks"]["fragments"] or ids & set(out["draft_scope"]["missing_ids"])
                     or any(i.get("id") in ids for i in out["validation"]["issues"])))


def shared_questions(batch, previous, records, prior, history, decisions, trial, request,
                     questions, initial, deadline):
    """An independent preview per side; no editing, no majority vote and no implicit acceptance."""
    pending = {k for q in questions for k in q["ids"]}
    lessons = {k:p["option"] for p in initial for k in p["ids"] if k in trial["undoable_ids"]}
    if not pending:
        return []
    instruction = request.instruction.strip()
    shared, consumed = [], set()
    for name,sites,items,active,taught in _members(trial,pending,lessons,deadline,instruction):
        if monotonic()>=deadline or len(shared)>=3:
            break
        if set(active)&consumed:
            continue
        labels = [trial["site_labels"][s] for s in sites]
        votes = {next((s for s,v in items[k][1].items() if v==lessons[k]), None) for k in taught}
        suggested = next(iter(votes)) if len(votes)==1 else None
        choices = []
        for side, label in zip(("inside","outside"),labels,strict=True):
            groups = defaultdict(list)
            for k in active:
                family, mapping = items[k]
                groups[family,mapping[side]].append(k)
            picks = [dict(family=f, option=o, ids=ids) for (f,o),ids in groups.items()]
            try:
                body = DrawingPreview(job_id=request.job_id,expected_head=request.expected_head,
                                      excluded_ids=trial["excluded_ids"],selections=initial+picks,
                                      instruction=instruction)
                plan = make_plan(batch,previous,records,prior,history,trial,body,decisions=decisions)
                if decisions:
                    check_plan_locks(previous,plan,decisions)
                summary = plan["summary"]
                if summary.get("preference_review") or not verified_cut_plan(plan,active):
                    break
                choices.append(dict(key=side, label=label, picks=picks, after=summary["after"],
                                    scope_complete=summary["scope_complete"], extra_count=summary["extra_count"]))
            except (Stage1Conflict,ValueError,RuntimeError):
                break
        if len(choices)==2:
            shared.append(dict(atom=name,ids=active,choices=choices,taught=taught,suggested=suggested,
                               conflict=bool(taught and not suggested),families=sorted({items[k][0] for k in active})))
            consumed.update(active)
    return shared
