"""Shared revision fixtures for checking current writes and historical reads."""

from tests.support.workflow import PASSWORD, good, login, upload, wait_job


def _path(root, version):
    return f"{root}/revisions/{version}"


def _finish(client, root, response):
    saved = good(response)
    wait_job(client, root, saved["job_id"])
    return saved["revision_id"]


def _state(client, root):
    project = root.rsplit("/", 1)[1]
    with client.app.state.store.connection() as db:
        return (
            db.execute("SELECT head_id FROM projects WHERE id=?", (project,)).fetchone()[0],
            *[
                db.execute(f"SELECT * FROM {table} WHERE project_id=? ORDER BY rowid", (project,)).fetchall()
                for table in ("revisions", "jobs", "workspace_manuscripts", "audit", "opinions")
            ],
        )


def _finish_import(client, root):
    # A different worker can finish both coverage jobs before the scaffold search.
    # Settle that original import before comparing every column of the job table.
    for job in good(client.get(root))["jobs"]:
        if job["kind"] == "scaffolds":
            wait_job(client, root, job["id"])


def _member(client, root, role, *, admin=False):
    store = client.app.state.store
    actor = store.add_user("peer", PASSWORD, admin=admin)
    if not admin:
        with store.connection(write=True) as db:
            db.execute("INSERT INTO members VALUES(?,?,?)", (root.rsplit("/", 1)[1], actor, role))
    login(client, "peer")
    return actor


def _reference(client, root, kind):
    document = upload(client, root, kind, "Example 1. Synthetic example.")
    return document, good(client.get(f"{root}/documents/{document}/evidence"))[0]["id"]
