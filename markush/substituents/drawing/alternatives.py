"""Compare and explicitly teach whole-batch recuts of a verified two-site split."""
from markush.revisions.changes import Stage1Conflict

from markush.chemistry import atom_variable_count, core_site_labels, labels, molecule, rebuild, split_linked_r_values
from markush.contracts import DrawingChoice
from markush.linked_r_batch import (hydrogen_cut_pairs, skip_linker, linked_r_chain,
                             remerge_linked_r_assignments)
from .catalog import assignment_owner, drawing_key, make_plan, same_formula
from markush.revisions.mutations import combo_key, term_key


MAX_COMPARE_ROWS = 64
MAX_TAIL_ATOMS = 64


def _comparable(plan, ids):
    """Only the scope result may differ. Unresolved assignments are not alternatives."""
    result = plan["outcome"]
    scope = result["draft_scope"]
    checks = result["validation"]["checks"]
    return (result["exact"] and set(result["verified_ids"]) == ids
            and set(scope["covered_ids"]) == ids and not scope["review"] and not scope.get("failed_combinations")
            and not result["validation"]["issues"] and not result["claim_issues"]
            and all(ok for key, ok in checks.items() if key != "scope")
            and not plan["summary"].get("blocked_reasons"))


def _terminal_h(fragment, edge):
    # Keep the terminal heavy atom on the inner side. An intact ring, a choice
    # between branch ends, or a labelled hydrogen alone cannot justify this cut.
    ends = [a.GetIdx() for a in fragment.GetAtoms()
            if a.GetAtomicNum() > 1 and a.GetDegree() == 1 and a.GetTotalNumHs()]
    if len(ends) != 1:
        return None
    pairs = set(hydrogen_cut_pairs(fragment, edge, ends))
    return next(iter(pairs)) if len(pairs) == 1 else None


def _tails(trial, edge):
    # Rejoin only the two variable values, never make a new scaffold match.
    # Require an ordinary split with a real atom on each side for every row.
    fixed = {}
    for key, parts in trial["auto"].items():
        links, ordinary = split_linked_r_values(parts)
        if links.keys() != {edge.near_site, edge.far_site}:
            return {}
        fragments = [molecule(value) for value in links.values()]
        if any(not mol or not mol.GetNumHeavyAtoms() for mol in fragments):
            return {}
        # Two internal dummy atoms disappear when the cut is undone.
        if sum(mol.GetNumAtoms() for mol in fragments) > MAX_TAIL_ATOMS + 2:
            return {}
        fixed[key] = ordinary
    merged = remerge_linked_r_assignments({**trial, "assignments": trial["auto"]})
    tails = {}
    for key, ordinary in fixed.items():
        if merged[key][:-1] != ordinary:
            return {}
        fragment = molecule(merged[key][-1])
        if not fragment or labels(fragment) != {edge.anchor: 1}:
            return {}
        tails[key] = ordinary, fragment
    return tails


def one_recut_source(group, options, edge, *, trace, key):
    """Folding two labels does not by itself establish a common recut source."""
    from rdkit import Chem

    try:
        tails = _tails({**group, "auto": dict(enumerate(options))}, edge)
        return len(tails) == len(options) and len({
            (combo_key(ordinary), Chem.MolToSmiles(fragment, isomericSmiles=True))
            for ordinary, fragment in tails.values()
        }) == 1
    except (ValueError, RuntimeError, Stage1Conflict) as error:
        if trace:
            trace.error(key, "one_recut_source", error, stage="cut_review")
        return False


def _matches_cut(key, pair, edge):
    """A round trip cannot distinguish a terminal H from one borrowed further in."""
    near, far = pair
    if key == "direct":
        return term_key(near) == term_key(f"[*:{edge.anchor}]-[*:{edge.join}]")
    if key != "terminal_h" or term_key(far) != term_key(f"[H][*:{edge.join}]"):
        return False
    fragment = molecule(near)
    if fragment is None:
        return False
    ports = [a for a in fragment.GetAtoms() if not a.GetAtomicNum() and a.GetAtomMapNum() == edge.join]
    if len(ports) != 1 or ports[0].GetDegree() != 1:
        return False
    end = ports[0].GetNeighbors()[0]
    # The new port must replace an H on an end atom. The other neighbor
    # is the preceding heavy atom, not the scaffold port or a branch.
    return (end.GetAtomicNum() > 1 and end.GetDegree() == 2
            and any(a.GetAtomicNum() > 1 for a in end.GetNeighbors()))


def _recuts(trial, requested=None, *, trace=None, stage="cut_review"):
    """Only offer the same operation on every row. A missing cut vetoes that operation."""
    core = molecule(trial["core"])
    edges = linked_r_chain(core)
    if len(edges) != 1 or edges[0].bond_type != "SINGLE":
        return
    edge, = edges
    names = core_site_labels(core)
    near, far = (names[int(site[1:])] for site in (edge.near_site, edge.far_site))
    try:
        tails = _tails(trial, edge)
    except (ValueError, RuntimeError) as error:
        if trace:
            for identifier in trial["auto"]:
                trace.error(identifier, "_tails", error, stage=stage)
        return
    if not tails:
        return

    for key, label, split in (("direct", f"{near} 取单键直连", skip_linker),
                              ("terminal_h", f"{far} 取末端 H", _terminal_h)):
        if requested and requested != key:
            continue
        try:
            assignments = {}
            for identifier, (ordinary, fragment) in tails.items():
                pair = split(fragment, edge)
                if not pair or not _matches_cut(key, pair, edge):
                    break
                assignments[identifier] = [*ordinary, f"{edge.near_site}={pair[0]}", f"{edge.far_site}={pair[1]}"]
            if assignments.keys() == trial["auto"].keys():
                yield key, label, assignments
        except (ValueError, RuntimeError) as error:
            if trace:
                trace.error(identifier, "_recuts", error, stage=stage)


def reviewed_cuts(group, parts, input_key, *, trace=None, key=None, stage="cut_review"):
    """Include valid alternatives for one row, including in mixed or partially solved batches."""
    options = [parts]
    seen = {combo_key(parts)}
    try:
        for _, _, values in _recuts({**group, "auto":{key:parts}}, trace=trace, stage=stage):
            choice = values[key]
            signature = combo_key(choice)
            if (signature not in seen and rebuild(group["core"],choice,x_sites=atom_variable_count(group),
                    atom_choices=group.get("atom_choices"), input_key=input_key) == input_key):
                options.append(choice)
                seen.add(signature)
    except (ValueError, RuntimeError, Stage1Conflict) as error:
        if trace:
            trace.error(key, "reviewed_cuts", error, stage=stage)
        # One incomplete search cannot justify auto-filling any of its cuts.
        return [parts]
    return options


def _family(options):
    """A common action is backed by a separate, concrete split for every member."""
    return dict(key="F1", ids=list(options[0][2]), reason="已选过相连 R 位切法，可改选或撤回。",
                options=[dict(key=f"O{i}", scope_option=key, scope_label=label, assignments=values, suggested_ids=[])
                         for i, (key,label,values) in enumerate(options, 1)])


def reopen_scope_family(group, auto, rows, history, *, trace=None):
    """Recover saved choices from fresh cuts, never by trusting fragments in history."""
    if not 1 <= len(auto) <= MAX_COMPARE_ROWS:
        return None
    signature = drawing_key(group)
    inputs = {r["id"]:r["key"] for r in rows}
    regular = {}
    for key, parts in auto.items():
        item = history.get(key, {})
        old = item.get("before")
        if (item.get("drawing") == signature and item.get("chosen") and old and old.get("formula")
                and same_formula(old["formula"], group) and combo_key(old["parts"]) == combo_key(parts)):
            regular[key] = parts
    if not regular:
        return None
    options = [("conventional", "常规切法", regular)]
    for key, label, terms in _recuts({**group, "auto":regular}, trace=trace, stage="history"):
        try:
            if all(rebuild(group["core"], parts, x_sites=atom_variable_count(group),
                           atom_choices=group.get("atom_choices"), input_key=inputs[k]) == inputs[k] for k, parts in terms.items()):
                options.append((key, label, terms))
        except (ValueError, RuntimeError) as error:
            if trace:
                for identifier in terms:
                    trace.error(identifier, "reopen_scope_family", error, stage="history")
    if len(options) == 1 or not all(
            any(list(combo_key(values[k])) == history[k]["chosen"] for _,_,values in options) for k in regular):
        return None
    return _family(options)


def _eligible(previous, records, history, decisions, trial, body):
    if (not 2 <= len(records) <= MAX_COMPARE_ROWS or body.selections or body.excluded_ids or body.undo_ids or body.lock
            or trial["protected_ids"] or trial["excluded_ids"] or trial["undoable_ids"]
            or trial["families"] or trial["pending"]):
        return False
    ids = {r["id"] for r in records}
    if (len(ids) != len(records) or ids != trial["auto"].keys() or ids.intersection(history)
            or any(d["id"] in ids for d in decisions)):
        return False
    if not previous:
        return True
    # Comparing a fresh drawing must not silently replace a different, already
    # verified cut, even on an older revision with no explicit teaching record.
    if len(previous["groups"]) != 1 or previous.get("write_combination_limits"):
        return False
    old, = previous["groups"]
    return (same_formula(old, trial) and old["assignments"].keys() == ids
            and old.get("combinations") is None and not old.get("sub_definitions") and not old.get("partial_evidence")
            and all(combo_key(old["assignments"][k]) == combo_key(parts) for k, parts in trial["auto"].items()))


def _plans(batch, previous, records, prior, history, decisions, trial, body, baseline=None):
    if not _eligible(previous, records, history, decisions, trial, body):
        return
    regular = body.model_copy(update={"scope_option":None})
    if baseline is None:
        baseline = make_plan(batch, previous, records, prior, history, trial, regular)
    rules = baseline["rules"]
    ids = set(trial["auto"])
    if (not baseline["outcome"]["draft_scope"]["extra_count"] or rules.get("write_combination_limits")
            or len(rules["groups"]) != 1 or not _comparable(baseline, ids)):
        return
    group, = rules["groups"]
    if (not same_formula(group, trial) or group["assignments"] != trial["auto"]
            or group.get("combinations") is not None or group.get("sub_definitions")):
        return
    for key, label, assignments in _recuts(trial, body.scope_option):
        # Send this server-generated choice through the same membership, rebuild,
        # whole-document validation and history path as an explicit manual pick.
        family = _family([(key, label, assignments)])
        choice = DrawingChoice(family=family["key"], option=family["options"][0]["key"], ids=family["ids"])
        request = regular.model_copy(update={"selections":[choice], "learned_ids":choice.ids})
        menu = {**trial, "auto":{}, "auto_ids":[], "families":[family]}
        try:
            plan = make_plan(batch, previous, records, prior, history, menu, request)
        except (ValueError, RuntimeError, Stage1Conflict):
            # A rejected cut or failed calculation says nothing about the baseline.
            continue
        if _comparable(plan, ids):
            if not previous:
                # No saved draft exists on the first drawing. Undo must restore
                # the independently verified regular cut, not delete the only group.
                for identifier, lesson in plan["teaching"].items():
                    lesson["before"] = assignment_owner([group], identifier)
            yield key, label, plan


def scope_options(batch, previous, records, prior, history, decisions, trial, body, baseline):
    """At most two fresh full plans. Return observations only, never a selection or a plan."""
    comparisons = []
    for key, label, plan in _plans(batch, previous, records, prior, history, decisions, trial, body, baseline):
        outcome = plan["outcome"]
        scope = outcome["draft_scope"]
        comparisons.append(dict(key=key, label=label, verified=len(outcome["verified_ids"]),
                                extra_count=scope["extra_count"], scope_complete=scope["complete"],
                                ids=[row["id"] for row in records]))
    return comparisons


def scope_plan(batch, previous, records, prior, history, decisions, trial, body):
    """A comparison result is never a ticket. Recompute both plans before preview."""
    for key, label, plan in _plans(batch, previous, records, prior, history, decisions, trial, body):
        summary = plan["summary"]
        summary.update(scope_option=key, scope_label=label, requires_confirmation=True)
        summary["risks"].append(f"本批改为{label}，请确认变量取值和成文范围。撤回示教可恢复原切法。")
        plan["rules"]["reason"] += f"，{label}"
        return plan
    raise Stage1Conflict("当前整批无法安全采用该切法。请核对本稿取值、既有示教和例外后重新试算。")
