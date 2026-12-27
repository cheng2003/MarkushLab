"""Interpret pre-confirmation review records without rewriting the user's history."""

from functools import lru_cache
from graphlib import CycleError, TopologicalSorter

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


def _prior_revision(db, cursor, parent):
    # A historical copy keeps the previous head as its parent. Only its
    # selected snapshot can prove which series of port edits was inherited.
    copy = db.execute(
        """
        SELECT r.project_id,r.batch_id,r.rowid,r.data,h.decisions
        FROM revisions r JOIN stage1_drawing_history h ON h.revision_id=r.id
        JOIN audit a ON a.project_id=r.project_id AND a.target=r.id AND a.action='revision.restore'
        WHERE r.id=? AND r.stage=1
    """,
        (cursor,),
    ).fetchone()
    if not copy:
        return (parent,) if parent else ()
    project, batch, order, data, history = copy
    reports = [
        decode(r[0])
        for r in db.execute(
            """
        SELECT target FROM audit WHERE project_id=? AND action='revision.restore_source'
        AND json_extract(CASE WHEN json_valid(target) THEN target END,'$.revision_id')=?
    """,
            (project, cursor),
        )
    ]
    reference = None
    if reports:
        if len(reports) != 1 or reports[0].get("batch_id") != batch or reports[0].get("parent_id") != parent:
            return None
        reference = reports[0].get("restored_from")
        if not reference:
            return None

    # Legacy copies had no structured source. Never use a reason or a
    # shortened id. Require the complete history and the same rules, except
    # for the two fields that restoring a revision intentionally replaces.
    def content(raw):
        return {k: v for k, v in decode(raw).items() if k not in ("parent_id", "reason")}

    rules, decisions = content(data), decode(history)
    found = []
    for old in db.execute(
        """
      SELECT r.id,r.data,h.decisions FROM revisions r
      JOIN stage1_drawing_history h ON h.revision_id=r.id
      WHERE r.project_id=? AND r.batch_id=? AND r.stage=1 AND r.rowid<?
      AND ((? IS NOT NULL AND r.id=?) OR
           (? IS NULL AND NOT EXISTS (SELECT 1 FROM audit a WHERE a.project_id=r.project_id
                       AND a.target=r.id AND a.action='revision.restore')))
    """,
        (project, batch, order, reference, reference, reference),
    ):
        if content(old[1]) == rules and decode(old[2]) == decisions:
            found.append(old[0])
    return found


def mark_review_origins(db, revision, history, inherited_cut):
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

    @lru_cache(maxsize=64)
    def prior(cursor):
        current = snapshot(cursor)
        return _prior_revision(db, cursor, current[0]) if current else None

    def connects(key, cursor, item, restored):
        # A renumbering followed by a terminal expansion cannot in general
        # be verified as a single edit. Reuse the original one-step rules.
        source = item["source"]

        def same(left, right):
            return all(left.get(k) and left[k] == right.get(k) for k in ("chosen", "drawing"))

        if same(restored, item) or inherited_cut(key, restored, item):
            return True
        # A user can change a port and change it back. Several complete
        # snapshots may then be identical. Require every possible path to
        # establish the same origin, with no missing steps or cycles.
        pending = [(cursor, item)]
        edges = {}
        while pending:
            cursor, item = pending.pop()
            if cursor == source or cursor in edges:
                continue
            parents = prior(cursor)
            if not parents:
                return False
            edges[cursor] = parents
            for parent in parents:
                prev = snapshot(parent)
                old = prev[2].get(key, {}) if prev else {}
                if old.get("source") != source or old.get("batch_source") or old.get("manual_confirmation"):
                    return False
                if not same(old, item) and not inherited_cut(key, old, item):
                    return False
                pending.append((parent, old))
        try:
            TopologicalSorter(edges).prepare()
        except CycleError:
            return False
        return True

    def reviewed(key, item):
        cursor = revision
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
            # Later port edits can change both the cut keys and the drawing.
            # Match the event in its own revision, only after proving inheritance.
            restored = after[2].get(key, {})
            if restored.get("source") != source:
                break
            if not connects(key, cursor, item, restored):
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
                if _matches(event, key, restored, earlier, undo):
                    matches.append((event["source"], earlier))
            if len(matches) != 1:
                break
            cursor, item = matches[0]
            if item.get("review_only"):
                return True
            if item.get("manual_confirmation") or item.get("batch_source"):
                break
            source = item.get("source")
        return False

    for key, item in candidates.items():
        if actions.get(item["source"]) and reviewed(key, item):
            item["review_only"] = True
