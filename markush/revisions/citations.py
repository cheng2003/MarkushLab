"""Keep historical pages readable but check every inherited citation before publishing a new draft."""

from .conflicts import Stage1Conflict


def visible_page(db, project, identifier):
    return db.execute(
        """SELECT e.*,d.title,d.kind,d.publication,d.published,d.tags FROM evidence e
           JOIN documents d ON d.id=e.document_id
           JOIN projects p ON p.id=d.project_id AND p.deleted_at IS NULL
           WHERE e.id=? AND (d.project_id=? OR (d.kind='case' AND d.shared=1)) AND d.status='ready'""",
        (identifier, project),
    ).fetchone()


def check_draft_pages(db, project, rules):
    # Use the writer's transaction, including when a formula inherits references
    # from another version and is immediately confirmed in the same request.
    for kind in ("case", "support"):
        for identifier in dict.fromkeys(rules.get(f"{kind}_evidence_ids", ())):
            page = visible_page(db, project, identifier)
            if not page or page["kind"] != kind:
                raise Stage1Conflict("引用页已不可用，请重新选择依据。")
            if page["superseded"]:
                raise Stage1Conflict("引用页已被替换，请重新核对后保存新版本。")
