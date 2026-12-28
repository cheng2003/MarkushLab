"""Interpret pre-confirmation review records without rewriting the user's history."""

from functools import lru_cache
from graphlib import CycleError, TopologicalSorter

from markush.infrastructure.serialization import decode, encode
from markush.revisions.mutations import combo_key

from .identity import canonical_formula, drawing_key, value_digest


def _actions(db, revision, sources):
    return {
        row[0]: row[1]
        for row in db.execute(
            """
        SELECT origin.id, CASE WHEN count(a.action)>1 THEN 'ambiguous' ELSE max(a.action) END
        FROM revisions origin
        JOIN revisions current ON current.id=? AND current.project_id=origin.project_id
                                AND current.batch_id=origin.batch_id
        LEFT JOIN audit a ON a.target=origin.id AND a.project_id=current.project_id
          AND a.action IN ('revision.workspace_cut','revision.workspace_assignment',
                           'revision.workspace_recover','revision.workspace_restore_formula',
                           'revision.batch_drawing')
        WHERE origin.stage=1 AND origin.id IN (SELECT value FROM json_each(?))
        GROUP BY origin.id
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


def _proof_readers(db, revision, contexts, basis):
    """Scope all snapshot and row lookups to a single provenance check."""
    @lru_cache(maxsize=256)
    def normalized(raw):
        return drawing_key(decode(raw))

    def formula_key(formula):
        return normalized(encode(canonical_formula(formula)))

    @lru_cache(maxsize=32)
    def snapshot(source):
        # A missing coverage job is not evidence that the exception was closed.
        row = db.execute(
            """
          SELECT r.parent_id, json_extract(j.payload,'$.recovery'),h.decisions,r.data
          FROM revisions r JOIN revisions current ON current.id=? AND r.project_id=current.project_id
                                                   AND r.batch_id=current.batch_id
          JOIN jobs j ON j.target=r.id AND j.project_id=r.project_id AND j.kind='coverage'
          LEFT JOIN stage1_drawing_history h ON h.revision_id=r.id
          WHERE r.id=? AND r.stage=1
        """,
            (revision, source),
        ).fetchone()
        if row:
            # Every link, including the undo itself, must belong to the current
            # scope. A locally valid digest can still describe a different claim.
            rules = decode(row[3])
            if value_digest([rules["batch_id"], rules["scope"], rules["claims"]]) != contexts[0]:
                return None
            return row[0], decode(row[1]) if row[1] else {}, decode(row[2]) if row[2] else {}, rules

    @lru_cache(maxsize=32)
    def owners(source):
        snap = snapshot(source)
        if not snap:
            return None
        rules = snap[3]
        valid = (contexts[0], value_digest([*basis, rules.get("write_combination_limits")]))
        rows = {}
        for group in rules["groups"]:
            for key in group["assignments"]:
                rows[key] = None if key in rows else group
        return valid, rows

    @lru_cache(maxsize=64)
    def prior(cursor):
        current = snapshot(cursor)
        return _prior_revision(db, cursor, current[0]) if current else None

    def proven(key, cursor, item):
        evidence = owners(cursor)
        if (
            not evidence
            or not item.get("source")
            or any(
                item.get(k)
                for k in ("review_only", "manual_confirmation", "batch_source", "origin_unverified")
            )
        ):
            return False
        allowed, rows = evidence
        group = rows.get(key)
        if (
            not group
            or ("context" in item and item["context"] not in allowed)
            or key in group.get("partial_evidence", {})
        ):
            return False
        chosen = list(combo_key(group["assignments"][key]))
        if item.get("chosen") != chosen or item.get("drawing") != formula_key(group):
            return False
        if "state" not in item:
            # Pre-owner drawings must still match the rule saved in their own revision.
            return True
        state = item["state"]
        return bool(
            state
            and not state.get("conflict")
            and state.get("name") == group["name"]
            and formula_key(state["formula"]) == item["drawing"]
            and list(combo_key(state["parts"])) == chosen
        )

    return snapshot, prior, proven


def mark_review_origins(db, revision, history, inherited_cut):
    # A review audit can show which screen changed a choice. It cannot tell
    # which of the selected rows were clicked or followed a batch action.
    candidates = {
        key: item
        for key, item in history.items()
        if item.get("chosen")
        and not any(item.get(k) for k in ("batch_source", "manual_confirmation", "review_only"))
    }
    if not candidates:
        return
    for item in candidates.values():
        if not isinstance(item.get("source"), str) or not item["source"]:
            item["origin_unverified"] = True
    candidates = {k: v for k, v in candidates.items() if not v.get("origin_unverified")}
    if not candidates:
        return
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='audit'").fetchone():
        for item in candidates.values():
            item["origin_unverified"] = True
        return
    actions = _actions(db, revision, {item["source"] for item in candidates.values()})
    # Accept the same two scope digests as inherit_teaching, against this
    # revision's real claims. A stale lesson can still be a protected choice.
    data = decode(db.execute("SELECT data FROM revisions WHERE id=?", (revision,)).fetchone()[0])
    basis = [data["batch_id"], data["scope"], data["claims"]]
    contexts = (value_digest(basis), value_digest([*basis, data.get("write_combination_limits")]))

    snapshot, prior, proven = _proof_readers(db, revision, contexts, basis)

    # A shared history is a graph of revisions. Traverse that graph once per
    # source, but prove each row independently across every possible edge.
    by_source = {}
    for key, item in candidates.items():
        by_source.setdefault(item["source"], {})[key] = item
    traced = {}

    def matches(key, current, previous, source, parent, *, terminal=False):
        try:
            old = previous.get(key, {})
            if old.get("source") != source or not proven(key, parent, old):
                return False
            if all(old.get(k) and old[k] == current.get(k) for k in ("chosen", "drawing")):
                return True
            return not terminal and inherited_cut(key, old, current)
        except (KeyError, ValueError, TypeError, RuntimeError, AttributeError, IndexError):
            # Never use one malformed row to invalidate an unrelated example.
            return False

    def trace(cursor, source, items):
        valid = set()
        for key, item in items.items():
            try:
                if proven(key, cursor, item):
                    valid.add(key)
            except (KeyError, ValueError, TypeError, RuntimeError, AttributeError, IndexError):
                continue
        if cursor == source:
            saved = snapshot(source)[2] if valid else {}
            return {k for k in valid if matches(k, items[k], saved, source, cursor, terminal=True)}

        # Identical copies can follow different edits. Require every possible
        # path to establish the same origin, with no missing steps or cycles.
        pending = [cursor]
        edges = {}
        while pending and valid:
            node = pending.pop()
            if node == source or node in edges:
                continue
            parents = prior(node)
            if not parents:
                return set()
            edges[node] = parents
            current = items if node == cursor else snapshot(node)[2]
            for parent in parents:
                prev = snapshot(parent)
                if not prev:
                    return set()
                valid = {k for k in valid if matches(k, current[k], prev[2], source, parent)}
                pending.append(parent)
        try:
            TopologicalSorter(edges).prepare()
        except CycleError:
            return set()
        return valid

    def connects(key, cursor, item):
        source = item["source"]
        if cursor != revision or item is not candidates.get(key):
            return key in trace(cursor, source, {key: item})
        if source not in traced:
            traced[source] = trace(cursor, source, by_source[source])
        return key in traced[source]

    def possible_recovery(key, source):
        # A missing action must not make a recovery look like a direct drawing.
        # A matching exception on the parent is a reason to abstain, never to
        # assert the type of the original choice.
        after = snapshot(source)
        if not after:
            return True
        if not after[0]:
            return False
        before = snapshot(after[0])
        if not before:
            return True
        decision = after[2].get(key, {})
        formula = (decision.get("state") or {}).get("formula") or {}
        return any(
            e.get("disposition") == "undo" and e.get("id") == key for e in before[1].get("events", ())
        ) or any(e.get("core") == formula.get("core") for e in before[1].get("removed", ()))

    def reviewed(key, item):
        """True is review-only, False is a traced drawing, None means the origin is unproven."""
        cursor = revision
        # A recovery can itself be withdrawn and recovered. Follow closed
        # records back to the actual choice, without recursing or guessing.
        seen = set()
        source = item["source"]
        while source and source not in seen:
            seen.add(source)
            if source not in actions:
                actions[source] = _actions(db, revision, {source}).get(source, "missing")
            action = actions[source]
            if action in ("revision.workspace_cut", "revision.workspace_assignment"):
                return True
            if action == "revision.batch_drawing":
                direct = snapshot(source)
                decision = direct[2].get(key, {}) if direct else {}
                if decision.get("source") == source and connects(key, cursor, item):
                    return False
                break
            if action not in ("revision.workspace_recover", "revision.workspace_restore_formula"):
                break
            after = snapshot(source)
            if not after or not (before := snapshot(after[0])):
                break
            # Later port edits can change both the cut keys and the drawing.
            # Match the event in its own revision, only after proving inheritance.
            restored = after[2].get(key, {})
            if restored.get("source") != source:
                break
            if not connects(key, cursor, item):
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
            if any(item.get(k) for k in ("manual_confirmation", "batch_source", "origin_unverified")):
                break
            source = item.get("source")
        return None

    for key, item in candidates.items():
        source = item["source"]
        if "context" in item and item["context"] not in contexts:
            item["origin_unverified"] = True
            continue
        # Pre-audit direct drawings in this same project and batch keep their
        # original semantics. A recovery must prove every step, including the
        # terminal drawing audit. Missing and foreign revisions cannot vote.
        try:
            if source in actions and actions[source] is None and not possible_recovery(key, source):
                original = snapshot(source)
                decision = original[2].get(key, {}) if original else {}
                if decision.get("source") == source and connects(key, revision, item):
                    continue
            origin = reviewed(key, item)
        except (KeyError, ValueError, TypeError, RuntimeError, AttributeError, IndexError):
            # A malformed historical event must not turn into a teaching example
            # or prevent the user from viewing the original decision.
            origin = None
        if origin is True:
            item["review_only"] = True
        elif origin is None:
            item["origin_unverified"] = True
