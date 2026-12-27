"""Interpret pre-confirmation review records without rewriting the user's history."""

from functools import lru_cache

from markush.infrastructure.serialization import decode, encode
from markush.revisions.mutations import combo_key


def _actions(db, revision, sources):
    return {
        row[0]: row[1]
        for row in db.execute(
            """
        SELECT a.target, a.action FROM audit a JOIN revisions origin ON origin.id=a.target
        JOIN revisions current ON current.id=? AND current.project_id=origin.project_id
                                AND current.batch_id=origin.batch_id
        WHERE a.project_id=current.project_id AND a.target IN (SELECT value FROM json_each(?))
        AND a.action IN ('revision.workspace_cut','revision.workspace_assignment',
                         'revision.workspace_recover','revision.workspace_restore_formula')
    """,
            (revision, encode(sorted(sources))),
        )
    }


def _matches(event, key, item, earlier, undo):
    if not item.get("drawing") or any(earlier.get(k) != item[k] for k in ("chosen", "drawing")):
        return False
    if undo:
        previous = event.get("previous") or ()
        return (
            event.get("id") == key
            and event.get("disposition") == "undo"
            and event.get("formula") == item["drawing"]
            and len(previous) == 1
            and list(combo_key(previous[0]["parts"])) == item["chosen"]
        )
    owner = earlier.get("state") or {}
    return (
        owner.get("name") == event.get("name")
        and event.get("core")
        and (owner.get("formula") or {}).get("core") == event["core"]
    )


def mark_review_origins(db, revision, history):
    # A review audit can show which screen changed a choice. It cannot tell
    # which of the selected rows were clicked or followed a batch action.
    candidates = {
        key: item
        for key, item in history.items()
        if item.get("chosen")
        and item.get("source")
        and not any(item.get(k) for k in ("batch_source", "manual_confirmation", "review_only"))
    }
    if (
        not candidates
        or not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='audit'").fetchone()
    ):
        return
    actions = _actions(db, revision, {item["source"] for item in candidates.values()})

    @lru_cache(maxsize=32)
    def snapshot(source):
        # A missing coverage job is not evidence that the exception was closed.
        row = db.execute(
            """
          SELECT r.parent_id, json_extract(j.payload,'$.recovery'),h.decisions
          FROM revisions r JOIN revisions current ON current.id=? AND r.project_id=current.project_id
                                                   AND r.batch_id=current.batch_id
          JOIN jobs j ON j.target=r.id AND j.project_id=r.project_id AND j.kind='coverage'
          LEFT JOIN stage1_drawing_history h ON h.revision_id=r.id
          WHERE r.id=? AND r.stage=1
        """,
            (revision, source),
        ).fetchone()
        if row:
            return row[0], decode(row[1]) if row[1] else {}, decode(row[2]) if row[2] else {}

    def reviewed(key, item):
        # A recovery can itself be withdrawn and recovered. Follow closed
        # records back to the actual choice, without recursing or guessing.
        seen = set()
        source = item["source"]
        while source and source not in seen:
            seen.add(source)
            if source not in actions:
                actions[source] = _actions(db, revision, {source}).get(source)
            action = actions[source]
            if action in ("revision.workspace_cut", "revision.workspace_assignment"):
                return True
            if not action:
                break
            after = snapshot(source)
            if not after or not (before := snapshot(after[0])):
                break
            undo = action == "revision.workspace_recover"
            field = "events" if undo else "removed"
            open_tokens = {e["token"] for e in after[1].get(field, ())}
            matches = []
            for event in before[1].get(field, ()):
                if not event.get("source") or not event.get("token") or event["token"] in open_tokens:
                    continue
                if undo and event.get("id") != key:
                    continue
                removal = snapshot(event.get("revision"))
                if not removal or removal[0] != event["source"]:
                    continue
                origin = snapshot(event["source"])
                earlier = origin[2].get(key, {}) if origin else {}
                if _matches(event, key, item, earlier, undo):
                    matches.append(earlier)
            if len(matches) != 1:
                break
            item = matches[0]
            if item.get("review_only"):
                return True
            if item.get("manual_confirmation") or item.get("batch_source"):
                break
            source = item.get("source")
        return False

    for key, item in candidates.items():
        if actions.get(item["source"]) and reviewed(key, item):
            item["review_only"] = True
