"""Read-only, matched whole-batch comparisons after a conventional two-site split."""
from fastapi import HTTPException

from .chemistry import core_site_labels, labels, molecule, split_linked_r_values
from .linked_r_batch import (_hydrogen_cut_pairs, _skip_linker, linked_r_chain,
                             remerge_linked_r_assignments)
from .stage1_drawing import make_plan


MAX_COMPARE_ROWS = 64
MAX_TAIL_ATOMS = 64


def _comparable(plan, ids):
    """Only the scope result may differ. Unresolved assignments are not alternatives."""
    result = plan["outcome"]
    scope = result["draft_scope"]
    checks = result["validation"]["checks"]
    return (result["exact"] and set(result["verified_ids"]) == ids
            and set(scope["covered_ids"]) == ids and not scope["review"]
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
    pairs = set(_hydrogen_cut_pairs(fragment, edge, ends))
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


def scope_options(batch, previous, records, prior, history, decisions, trial, body, baseline):
    """At most two fresh full plans. Return observations only, never a selection or a plan."""
    rules = baseline["rules"]
    if (not 2 <= len(records) <= MAX_COMPARE_ROWS or not baseline["outcome"]["draft_scope"]["extra_count"]
            or rules.get("write_combination_limits") or len(rules["groups"]) != 1
            or body.selections or body.excluded_ids or body.undo_ids or body.lock
            or trial["protected_ids"] or trial["excluded_ids"] or trial["undoable_ids"]):
        return []
    ids = {row["id"] for row in records}
    group = rules["groups"][0]
    if (len(ids) != len(records) or ids != trial["auto"].keys() or ids.intersection(history)
            or any(d["id"] in ids for d in decisions)
            or group["core"] != trial["core"] or group["assignments"] != trial["auto"]
            or group.get("combinations") is not None or group.get("sub_definitions")
            or not _comparable(baseline, ids)):
        return []
    core = molecule(trial["core"])
    edges = linked_r_chain(core)
    if len(edges) != 1 or edges[0].bond_type != "SINGLE":
        return []
    edge, = edges
    names = core_site_labels(core)
    near, far = (names[int(site[1:])] for site in (edge.near_site, edge.far_site))
    try:
        tails = _tails(trial, edge)
    except (ValueError, RuntimeError):
        return []
    if not tails:
        return []

    comparisons = []
    for key, label, split in (("direct", f"{near} 取单键直连", _skip_linker),
                              ("terminal_h", f"{far} 取末端 H", _terminal_h)):
        try:
            assignments = {}
            for identifier, (ordinary, fragment) in tails.items():
                pair = split(fragment, edge)
                if not pair:
                    break
                assignments[identifier] = [*ordinary, f"{edge.near_site}={pair[0]}", f"{edge.far_site}={pair[1]}"]
            if assignments.keys() != ids:
                continue
            plan = make_plan(batch, previous, records, prior, history, {**trial, "auto": assignments}, body)
        except (ValueError, RuntimeError, HTTPException):
            # A rejected cut or failed calculation says nothing about the baseline.
            continue
        if _comparable(plan, ids):
            outcome = plan["outcome"]
            scope = outcome["draft_scope"]
            comparisons.append(dict(key=key, label=label, verified=len(outcome["verified_ids"]),
                                    extra_count=scope["extra_count"], scope_complete=scope["complete"],
                                    ids=[row["id"] for row in records]))
    return comparisons
