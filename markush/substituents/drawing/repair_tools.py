"""Bounded first-drawing proposals, with independent full-batch evidence for every option."""

from collections import Counter
from math import isfinite
from time import monotonic

from markush.chemistry import identity, molecule
from markush.formulas.designs.chain_length import suggest_length
from markush.formulas.designs.preview_scope import preview_extras
from markush.formulas.designs.review import compare_outcomes
from markush.formulas.designs.series_frames import spread
from markush.infrastructure.ai_preview import checkpoint
from markush.revisions.mutations import combo_key, term_key
from markush.substituents.matching.candidates import suggest_missing_site
from markush.substituents.review.assignment_trace import input_assignment_trace

from .catalog import catalog
from .scratch import job_payload

_ACTIONS = ("atom", "length", "site")
_RESTRICTED = (
    "expected_head positions pins scope_option protected_ids excluded_ids undoable_ids previous_batch_ids "
    "manual_ids held_ids suspended_manual_ids learned_ids selections fragment_picks fragment_locks batches "
    "undo_ids history locks locked_ids check_cut_preference instruction atom_choices x1 x_sites "
    "equivalent_path_ids cut_ids reviewed_cut_ids sub_definitions"
).split()
_CHECK_FAILED = (KeyError, ValueError, RuntimeError, IndexError, OverflowError, TypeError)


def _check(deadline):
    checkpoint()
    if monotonic() >= deadline:
        raise TimeoutError


def _plain_structure(smiles):
    if not smiles or any(c in smiles for c in "@/\\"):
        return None
    mol = molecule(smiles)
    if (
        mol
        and not any(a.GetChiralTag() for a in mol.GetAtoms())
        and not any(b.GetStereo() for b in mol.GetBonds())
    ):
        return mol
    return None


def _partition(trial, ids):
    """Every input must be present exactly once as automatic, awaiting a choice, or mismatched."""
    auto = trial["auto"]
    pending = trial["pending"]
    if not auto or trial.get("position_choices") or (trial.get("network") or {}).get("blocked"):
        return False
    if any(
        p["code"] != "template_mismatch"
        or (p.get("diagnosis") or {}).get("kind") in ("stereo_mapping", "mapping_limit", "bond_review")
        for p in pending
    ):
        return False
    waiting = [key for family in trial["families"] for key in family["ids"]]
    return (
        len(ids) == len(auto) + len(pending) + len(waiting)
        and ids == auto.keys() | set(waiting) | {p["id"] for p in pending}
        and set(trial["auto_ids"]) == auto.keys()
    )


def _eligible(trial, records, deadline):
    if not trial.get("pending") or any(trial.get(field) for field in _RESTRICTED):
        return False
    ids = {r["id"] for r in records}
    if not _plain_structure(trial["core"]) or len(ids) != len(records) or not _partition(trial, ids):
        return False
    for row in records:
        _check(deadline)
        if not row["id"] or row["problems"] or row.get("warnings") or not row["key"]:
            return False
        mol = _plain_structure(row.get("raw") or row["key"])
        if not mol or identity(mol) != row["key"]:
            return False
    return True


def _seeds(trial, records):
    """Only discovery uses a sample. Try single mismatches too for heterogeneous failures."""
    distinct = {r["key"]: r for r in sorted(records, key=lambda r: (r["key"], r["id"]))}
    old = spread([r for r in distinct.values() if r["id"] in trial["auto"]], 8)
    misses = {p["id"]: p for p in trial["pending"]}
    targets = spread([r for r in distinct.values() if r["id"] in misses], 6)
    auto = {r["id"]: trial["auto"][r["id"]] for r in old}
    subsets = [targets] + ([[r] for r in targets] if len(targets) > 1 else [])
    for subset in subsets:
        seed = dict(core=trial["core"], auto=auto, pending=[misses[r["id"]] for r in subset])
        yield seed, old + subset


def _proposals(trial, records, actions, deadline):
    seeds = list(_seeds(trial, records))
    seen = {}
    for action in dict.fromkeys(actions):
        method = suggest_length if action == "length" else suggest_missing_site
        for index, (seed, rows) in enumerate(seeds):
            _check(deadline)
            key = (method, index)
            if key not in seen:
                seen[key] = method(seed, rows)
            hint = seen[key]
            if hint and hint.get("kind", "site") == action:
                yield action, hint
                break


def _replay(group, records, deadline):
    _check(deadline)
    result = catalog(job_payload(group, None, False, "", records, dict(protected=[], history={})))
    _check(deadline)
    if not _partition(result, {r["id"] for r in records}):
        raise ValueError("Unresolved assignment evidence")
    return result


def _ownership(group, auto, records, deadline):
    """Track positions in the original input. Identical fragments can move between atoms."""
    rules = {"groups": [dict(group, name="I", assignments=auto)]}
    by_id = {}
    for row in records:
        key = row["id"]
        if key not in auto:
            continue
        _check(deadline)
        trace = input_assignment_trace(row, rules)
        (assignment,) = trace["assignments"]
        terms = assignment["terms"]
        if (
            trace["status"] != "rebuilt"
            or assignment["missing_sites"]
            or not terms
            or any(t["alignment"] != "unique" or len(t["slots"]) != 1 for t in terms)
        ):
            raise ValueError("Uncertain atom assignment")
        by_id[key] = {
            (
                t["slots"][0],
                term_key(t["term"]),
                tuple(t["atom_indices"]),
                tuple(t["bond_indices"]),
                tuple(t["attachment_atoms"]),
            )
            for t in terms
        }
    return by_id


def _choices(group, trial, records, deadline, added=None):
    """Compare whole family options without depending on presentation IDs or display order."""
    options = Counter()
    rows = {r["id"]: r for r in records}
    for family in trial["families"]:
        ids = family["ids"]
        if not ids or len(family["options"]) < 2:
            raise ValueError("Incomplete family")
        subset = [rows[k] for k in ids]
        for option in family["options"]:
            if option.get("suggested_ids") or option["assignments"].keys() != set(ids):
                raise ValueError("Saved or incomplete choice")
            evidence = _ownership(group, option["assignments"], subset, deadline)
            if added:
                for terms in evidence.values():
                    # The new site must have exactly its old fixed value on every original option.
                    (extra,) = [term for term in terms if term[:2] == added]
                    terms.remove(extra)
            options[frozenset((k, frozenset(v)) for k, v in evidence.items())] += 1
    return options


def _pending(result):
    pending = [{k: p[k] for k in ("id", "code", "reason")} for p in result["pending"]]
    for family in result["families"]:
        reason = f"有 {len(family['options'])} 种取代基归属待选，请人工确认。"
        pending.extend(dict(id=key, code="ambiguous_assignment", reason=reason) for key in family["ids"])
    return pending


def _option(action, hint, records, before, ownership, deadline):
    group = {k: hint[k] for k in ("core", "x_sites", "atom_choices") if hint.get(k)}
    result = _replay(group, records, deadline)
    auto = result["auto"]
    delta = compare_outcomes(before["auto"], auto)
    projected = _ownership(group, auto, records, deadline)
    moved = {k for k in ownership.keys() & projected.keys() if not ownership[k] <= projected[k]}
    delta["changed"] = sorted(set(delta["changed"]) | moved)
    delta["preserved"] = not delta["changed"] and not delta["lost"]
    if not delta["preserved"] or not delta["gained"]:
        return None
    added = {term[:2] for k in ownership for term in projected[k] - ownership[k]}
    if len(added) != 1 or _choices(group, result, records, deadline, added.pop()) != before["choices"]:
        return None
    _check(deadline)
    extras = preview_extras(records, group, auto)
    _check(deadline)
    label = hint["label"]
    reason = {"atom": "将固定原子改为", "site": "补入取代位", "length": "调整连接段长度至"}[action]
    if action == "atom":
        label += f"（{' / '.join(group['atom_choices'][label])}）"
    pending = _pending(result)
    remaining = f"仍有 {len(pending)} 条待核对。" if pending else ""
    return dict(
        action=action,
        core=group["core"],
        label=hint["label"],
        reason=f"{reason} {label} 后，本机多回拼 {len(delta['gained'])} 条。{remaining}请复核位置与范围。",
        x_sites=group.get("x_sites", 0),
        atom_choices=group.get("atom_choices"),
        before=len(before["auto"]),
        after=len(auto),
        matched=sorted(auto),
        before_pending=_pending(before),
        pending=pending,
        before_extras=before["extras"],
        extra_count=extras,
        scope_complete=extras is not None,
        **delta,
    )


def repair_options(trial, records, *, previous=None, seconds=8, actions=_ACTIONS):
    """Return read-only proposals for a complete, unedited trial. Never adopt a drawing."""
    options = []
    if previous is not None or not actions or not isfinite(seconds) or seconds <= 0:
        return options
    deadline = monotonic() + seconds
    try:
        if any(action not in _ACTIONS for action in actions) or not _eligible(trial, records, deadline):
            return options
        group = dict(core=trial["core"])
        before = _replay(group, records, deadline)
        if before["auto"].keys() != trial["auto"].keys() or any(
            combo_key(terms) != combo_key(trial["auto"][key]) for key, terms in before["auto"].items()
        ):
            return options
        # Replay can refine the failure text. Keep the original explanation shown to the user.
        before["pending"] = trial["pending"]
        before["choices"] = _choices(group, before, records, deadline)
        if before["choices"] != _choices(group, trial, records, deadline):
            return options
        ownership = _ownership(group, before["auto"], records, deadline)
        _check(deadline)
        before["extras"] = preview_extras(records, group, before["auto"])
        for action, hint in _proposals(before, records, actions, deadline):
            try:
                option = _option(action, hint, records, before, ownership, deadline)
            except _CHECK_FAILED:
                continue
            _check(deadline)
            if option:
                options.append(option)
                if not option["pending"]:
                    break
    except (*_CHECK_FAILED, TimeoutError):
        # This optional preview cannot authorize a partial check. PreviewCancelled propagates.
        pass
    return options
