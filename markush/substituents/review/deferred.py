"""Persist unresolved trial dispositions with their original batch and formula, never an inferred assignment."""
from markush.infrastructure.serialization import decode


def _pending(summary):
    if not summary:
        return {}
    return {r["id"]: dict(line=r["line"], disposition=r["status"], reason=r.get("reason", ""),
                          code=r.get("code"), choices=r.get("choices", 0), formula=summary.get("formula"))
            for r in summary["rows"] if r["status"] in ("undecided", "unmatched", "excluded", "undo")
            and not r.get("retained")}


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
    return decode(row["deferred"]) if row["deferred"] else _pending(decode(row["summary"]))


def carry_deferred(db, project, rules, records, outcome, source):
    assigned = {k for g in rules["groups"] for k in g["assignments"]}
    missing = {r["id"]: r["line"] for r in records if not r["problems"] and r["id"] not in assigned}
    if not missing:
        return {}
    current = _pending((outcome or {}).get("drawing_summary"))
    if not missing.keys() <= current.keys():
        previous = deferred_for(db, project, rules["batch_id"], source or rules.get("parent_id"))
        current = {**previous, **current}
    if not current:
        return {}
    from markush.substituents.drawing.catalog import drawing_key
    signatures = {drawing_key(g) for g in rules["groups"]}
    return {key: entry for key, entry in current.items() if missing.get(key) == entry["line"] and
            (entry.get("formula") in signatures or (not entry.get("formula") and source)
             or entry.get("disposition") in ("excluded", "undo"))}


def current_exceptions(deferred, history, rules, records):
    """Reattach only proven drawing aliases. Old exclusions never block a new formula."""
    from markush.substituents.drawing.catalog import drawing_key, excluded_drawings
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
    if not result.get("unassigned_ids"):
        return result
    from markush.substituents.drawing.catalog import history_for
    missing = set(result["unassigned_ids"])
    deferred = deferred_for(db, project, rules["batch_id"], revision)
    return {**result, "deferred": current_exceptions(deferred, history_for(db, revision), rules,
                                                      (r for r in records if r["id"] in missing))}
