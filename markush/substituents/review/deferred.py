"""Persist unresolved trial dispositions with their original batch and formula, never an inferred assignment."""
from markush.infrastructure.serialization import decode
from markush.revisions.mutations import combo_key
from ..drawing.identity import drawing_key
from ..matching.uncertainty import UNRESOLVED_COMPETITOR


def _pending(summary):
    pending = {}
    for row in (summary or {}).get("rows", []):
        status = row["status"]
        if status not in ("undecided", "unmatched", "excluded", "undo"):
            continue
        entry = dict(line=row["line"], disposition=status, reason=row.get("reason", ""),
                     code=row.get("code"), choices=row.get("choices", 0), formula=summary.get("formula"))
        if row.get("retained"):
            if status != "unmatched" or entry["code"] not in UNRESOLVED_COMPETITOR:
                continue
            entry["retained"] = row["retained"]
        pending[row["id"]] = entry
    return pending


def deferred_for(db, project, batch, revision):
    if not revision:
        return {}
    row = db.execute("""SELECT json_extract(j.payload,'$.deferred') AS deferred,
                        json_extract(j.result,'$.drawing_summary') AS summary
                        FROM jobs j JOIN revisions r ON r.id=j.target AND r.project_id=j.project_id
                        WHERE j.project_id=? AND j.kind='coverage' AND j.target=? AND r.batch_id=? AND r.stage=1""",
                     (project, revision, batch)).fetchone()
    if not row:
        return {}
    # Older payloads may include unassigned rows but omit retained warnings.
    pending = _pending(decode(row["summary"]))
    if not row["deferred"]:
        return pending
    return {**{k: v for k, v in pending.items() if v.get("retained")}, **decode(row["deferred"])}


def _owners(rules, keys):
    owners = {}
    for group in rules["groups"]:
        for key in keys.intersection(group["assignments"]):
            owners.setdefault(key, []).append(group)
    return owners


def _same_assignment(before, after):
    signatures = {}

    def identity(key, groups):
        for group in groups:
            if id(group) not in signatures:
                signatures[id(group)] = drawing_key(group)
        return sorted((signatures[id(group)], combo_key(group["assignments"][key])) for group in groups)

    for key in before.keys() & after.keys():
        if identity(key, before[key]) == identity(key, after[key]):
            yield key


def carry_deferred(db, project, rules, records, outcome, source):
    """Only the exact same batch, input line and assignment can inherit a retained warning."""
    origin = source or rules.get("parent_id")
    previous = deferred_for(db, project, rules["batch_id"], origin)
    summary = (outcome or {}).get("drawing_summary")
    current = _pending(summary)
    if not previous and not current:
        return {}
    lines = {r["id"]: r["line"] for r in records if not r["problems"]}
    assigned = _owners(rules, previous.keys() | current.keys())
    retained = {k for k, v in previous.items() if v.get("retained") and k in assigned}
    if retained:
        prior = db.execute("""SELECT data FROM revisions WHERE id=? AND project_id=? AND batch_id=? AND stage=1""",
                           (origin, project, rules["batch_id"])).fetchone()
        before = _owners(decode(prior["data"]), retained)
        # Re-selecting the same old cut says nothing about a different competing drawing.
        resolved = {r["id"] for r in (summary or {}).get("rows", [])
                    if r["status"] in ("selected", "automatic") and summary.get("formula")
                    and previous.get(r["id"], {}).get("formula") == summary["formula"]}
        for key in _same_assignment(before, assigned):
            entry = previous[key]
            if (key not in resolved and set(entry["retained"]) == {g["name"] for g in before[key]}):
                current.setdefault(key, dict(entry, retained=[g["name"] for g in assigned[key]]))
    signatures = {drawing_key(g) for g in rules["groups"]}
    result = {}
    for key, entry in {**previous, **current}.items():
        if lines.get(key) != entry["line"]:
            continue
        if entry.get("retained"):
            if key in current and key in assigned:
                result[key] = entry
        elif key not in assigned and (entry.get("formula") in signatures or (not entry.get("formula") and source)
                                     or entry.get("code") in UNRESOLVED_COMPETITOR
                                     or entry.get("disposition") in ("excluded", "undo")):
            result[key] = entry
    return result


def current_exceptions(deferred, history, rules, records):
    """Reattach only proven drawing aliases. Old exclusions never block a new formula."""
    from markush.substituents.drawing.ownership import excluded_drawings
    signatures = {drawing_key(g) for g in rules["groups"]}
    current = dict(deferred)
    for row in records:
        key = row["id"]
        entry = current.get(key, {})
        if row["problems"] or (entry and entry.get("disposition") not in ("excluded", "undo")):
            continue
        original = entry.get("formula")
        if original in signatures:
            continue
        decision = history.get(key, {})
        blocked = excluded_drawings(decision)
        if not entry and not blocked:
            continue
        # Older versions may have discarded the deferred record on an edit.
        # A surviving, unique exception must be backed by the drawing history.
        if entry.get("disposition") != "undo" and blocked:
            aliases = next((set(a) for a in decision.get("exclusion_aliases", ()) if original in a),
                           {original} if original else blocked)
            matches = signatures & aliases & blocked
            if matches:
                current[key] = dict(line=row["line"], disposition="excluded",
                                    formula=next(iter(matches)) if len(matches) == 1 else None)
                continue
        current[key] = dict(line=row["line"], disposition="unmatched", code="former_drawing",
                            reason="原通式已移出或修改，此编号在当前方案中尚未分配。请返回通式设计重新匹配。")
    return current


def checked_with_evidence(db, project, revision, rules, result, records):
    from markush.substituents.drawing.catalog import history_for
    missing = set(result.get("unassigned_ids", ()))
    deferred = deferred_for(db, project, rules["batch_id"], revision)
    if not missing:
        return {**result, "deferred": deferred} if deferred else result
    return {**result, "deferred": current_exceptions(deferred, history_for(db, revision), rules,
                                                      (r for r in records if r["id"] in missing))}
