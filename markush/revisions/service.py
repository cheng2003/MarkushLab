"""Coordinate one revision on the caller's open transaction, including inherited review state.

The writer owns no transaction or connection lifecycle. Its writes, inherited decisions
and any subsequent receipt or manuscript insert must succeed or roll back together.
"""

from markush.errors import InvalidInput
from .citations import check_draft_pages


def _prepare_rules(rules):
    if rules["stage"] == 1:
        from markush.formulas.names import naming_issues
        if conflicts := naming_issues(rules):
            raise InvalidInput(conflicts[0]["reason"])
    if any(group.get("partial_evidence") for group in rules["groups"]):
        from markush.substituents.review.partial_evidence import clear_stale_partial_evidence
        rules = {**rules, "groups": [clear_stale_partial_evidence(group) for group in rules["groups"]]}
    return rules


def _inherit_revision(db, project, identifier, rules, records, action, outcome, *, decision_change,
                      lock_proof, teaching, structure_add, structure_release, disposition_source):
    # Locks and decisions always follow the parent. Restored teaching may come
    # from a different revision of the same batch, including a blank snapshot.
    if rules["stage"] == 1 and (rules["parent_id"] or decision_change or teaching or structure_add or structure_release):
        from .decisions import inherit_decisions
        from markush.substituents.drawing.catalog import inherit_teaching
        from . import structure_locks
        parent = inherit_decisions(db, project, identifier, rules, records, outcome, decision_change, lock_proof,
                                   restoring=action == "revision.restore")
        lesson_source = parent
        if action == "revision.restore" and disposition_source:
            lesson_source = db.execute("""SELECT id,data FROM revisions
                WHERE id=? AND project_id=? AND batch_id=? AND stage=1""",
                                       (disposition_source, project, rules["batch_id"])).fetchone()
            if lesson_source is None:
                raise ValueError("无法核对历史稿的示教来源。")
        inherit_teaching(db, identifier, rules, teaching, parent=lesson_source)
        structure_locks.inherit(db, identifier, parent["id"] if parent else None, rules["groups"],
                                add=structure_add, release=structure_release)


def _coverage_payload(db, project, rules, records, prior, outcome, auto_total, alignment, disposition_source):
    payload = {"records": records, "rules": rules, "prior": prior, "auto_total": auto_total}
    if rules["stage"] == 1:
        # Keep the reason a row was deferred separate from the chemistry verdict.
        # A later calculation must never silently promote a candidate to an assignment.
        from markush.substituents.review.deferred import carry_deferred
        if deferred := carry_deferred(db, project, rules, records, outcome, disposition_source):
            payload["deferred"] = deferred
    if alignment is not None:
        payload["alignment"] = alignment
    return payload


def save_revision(writer, rules, records, prior, action, outcome, *,
                  auto_total, alignment, decision_change, lock_proof, teaching,
                  structure_add, structure_release, disposition_source, recovery):
    db, project = writer.db, writer.project
    rules = _prepare_rules(rules)
    check_draft_pages(db, project, rules)
    identifier = writer.insert(rules)
    _inherit_revision(db, project, identifier, rules, records, action, outcome, decision_change=decision_change,
                      lock_proof=lock_proof, teaching=teaching, structure_add=structure_add,
                      structure_release=structure_release, disposition_source=disposition_source)
    writer.set_head(identifier)
    payload = _coverage_payload(db, project, rules, records, prior, outcome, auto_total, alignment, disposition_source)
    if rules["stage"] == 1:
        from markush.substituents.review.recovery import carry
        state = carry(db, project, identifier, rules, outcome, disposition_source, action, recovery or {})
        if state:
            payload["recovery"] = state
        if recovery and recovery.get("pending"):
            payload.setdefault("deferred", {}).update(recovery["pending"])
    job = writer.coverage_job(identifier, payload, outcome)
    writer.record_action(action, identifier)
    return {"revision_id": identifier, "job_id": job}
