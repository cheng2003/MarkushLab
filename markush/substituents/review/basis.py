"""Read one revision and the evidence that belongs to it in the caller's transaction."""
from ...chemistry import linked_r_layout, molecule
from markush.revisions.commit import completed_coverage
from markush.revisions.decisions import decisions_for
from markush.substituents.drawing.catalog import drawing_key, history_for
from markush.revisions.mutations import combo_key
from ...storage import decode
from .deferred import checked_with_evidence
from .stereo import stereo_preference


def read_review_basis(db, project, revision, row, assessments, scoped):
    """Read all evidence from the caller's transaction, never from a later revision."""
    records = scoped(db, "batches", project, row["batch_id"])["records"]
    job = completed_coverage(db, project, revision)
    checked = assessments.read(db, row, job, records).result
    rules = decode(row["data"])
    records = decode(records)
    return review_basis(db, project, revision, row, records, rules, checked)


def review_basis(db, project, revision, row, records, rules, checked):
    """Attach only decisions and history that still apply to this drawing and assignment."""
    checked = checked_with_evidence(db, project, revision, rules, checked, records)
    history = history_for(db, revision)
    origins, confirmations = {}, {}
    for group in rules["groups"]:
        if not history or not linked_r_layout(molecule(group["core"])):
            continue
        signature = drawing_key(group)
        for key, parts in group["assignments"].items():
            prior = history.get(key, {})
            if prior.get("drawing") == signature and prior.get("chosen") == list(combo_key(parts)):
                if prior.get("manual_confirmation"):
                    confirmations[group["name"], key] = prior["manual_confirmation"]
                source = prior.get("batch_source")
                origins[group["name"], key] = ("按位置批选" if source == "按位置批选" else
                                               "批量应用" if source else
                                               "核对页调整" if prior.get("review_only") else
                                               "旧选择（来源待核对）" if prior.get("origin_unverified") else "人工选择")
    checked = dict(checked, stereo_preference=stereo_preference(db, project, row["batch_id"]),
                   source_revision=revision, source_origins=origins, source_confirmations=confirmations)
    return records, rules, checked, decisions_for(db, revision)
