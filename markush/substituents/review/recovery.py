"""Per-revision exceptions and removed drawings, scoped to the original project and batch."""
from collections import defaultdict
from copy import deepcopy

from fastapi import Depends, HTTPException
from pydantic import Field

from .assignment_trace import input_assignment_trace
from markush.contracts import Strict
from markush.revisions.changes import edit_alignment, normalize_evidence, summarize_change
from markush.revisions.decisions import decisions_for
from markush.substituents.matching.site_mapping import pair_groups
from markush.substituents.drawing.catalog import (_eligible, _exceptions, _formula, catalog, drawing_context, drawing_key,
                             excluded_drawings, history_for, same_formula)
from markush.revisions.mutations import combo_key
from markush.storage import decode, encode, fingerprint
from markush.work import calculate
from .deferred import deferred_for


def _payload(db, project, batch, revision):
    if revision:
        row = db.execute("""SELECT json_extract(j.payload,'$.recovery') FROM revisions r JOIN jobs j
                         ON j.target=r.id AND j.project_id=r.project_id AND j.kind='coverage'
                         WHERE r.project_id=? AND r.batch_id=? AND r.stage=1 AND r.id=?""",
                         (project, batch, revision)).fetchone()
        if row and row[0]:
            return decode(row[0])
    return {}


def _rules(db, project, batch, revision):
    if revision:
        row = db.execute("SELECT data FROM revisions WHERE project_id=? AND batch_id=? AND id=? AND stage=1",
                         (project, batch, revision)).fetchone()
        if row:
            return decode(row[0])
    return {"groups": []}


def _owners(rules, key):
    return [dict(name=g["name"], parts=g["assignments"][key])
            for g in rules["groups"] if key in g["assignments"]]


def destinations(records, before, after, affected):
    result = []
    for r in records:
        if r["problems"] or r["id"] not in affected:
            continue
        old, new = ([v["name"] for v in _owners(draft, r["id"])] for draft in (before, after))
        result.append(dict(line=r["line"], id=r["id"], before=old, after=new,
                           result="unassigned" if not new else "kept" if set(new) & set(old) else "moved"))
    return result


def _aliases(item, signature):
    return next((set(a) for a in item.get("exclusion_aliases", ()) if signature in a), {signature})


def _token(*parts):
    return fingerprint(encode(parts))


def _same_withdrawal(event, parent, previous, rules, unchanged):
    """Require an uninterrupted chain of matching owners, drawing and restrictions."""
    if (event["disposition"] != "undo" or not event.get("source") or not event.get("group")
            or event.get("verified_through", event["revision"]) != parent
            or event["group"] != event.get("edited_group") or event["group"] not in unchanged
            or len(event.get("previous") or ()) != 1 or event["previous"][0]["name"] != event["group"]):
        return False
    # Check each edge, including revisions which only changed claim text.
    # A missing or changed context must leave verified_through behind.
    for field in ("batch_id", "scope", "claims", "write_combination_limits"):
        if previous.get(field) is None or previous[field] != rules.get(field):
            return False
    key = event["id"]
    return (event["retained"] == _owners(previous, key) == _owners(rules, key)
            and all(owner["name"] in unchanged for owner in event["retained"]))


def carry(db, project, revision, rules, outcome, source, action, change):
    """Called inside save_revision. Do not infer an operation time from a later edit."""
    batch = rules["batch_id"]
    parent = source or rules["parent_id"]
    state = _payload(db, project, batch, parent)
    # Decision-only revisions share the previous calculation. Its drawing
    # summary describes an earlier action, never another withdrawal.
    summary = {} if action.startswith(("assignment.", "structure.")) else (outcome or {}).get("drawing_summary", {})
    if not (state or summary or change or action == "revision.workspace_organize"):
        return {}
    history = history_for(db, revision)
    events = state.get("events", [])
    removed = state.get("removed", [])
    closed = set(change.get("closed", ()))
    events = [e for e in events if e["token"] not in closed and
              (e["disposition"] != "excluded" or e["formula"] in excluded_drawings(history.get(e["id"], {})))]
    removed = [e for e in removed if e["token"] != change.get("restored")]
    moment = db.execute("SELECT created FROM revisions WHERE id=?", (revision,)).fetchone()[0]
    previous = _rules(db, project, batch, parent)
    if events:
        # Follow a continuous edit only. Once a group is removed, reusing its
        # display name cannot reconnect an exception to another scaffold.
        old, new = ({g["name"]: g for g in data["groups"]} for data in (previous, rules))
        paired = {g["name"]: name for name, g in pair_groups(old, new).items()}
        unchanged = {name for name in old.keys() & new.keys()
                     if paired.get(name) == name and
                     {k: v for k, v in old[name].items() if k != "assignments"} ==
                     {k: v for k, v in new[name].items() if k != "assignments"}}
        for e in events:
            e["edited_group"] = paired.get(e.get("edited_group", e["group"]))
            if not source and _same_withdrawal(e, parent, previous, rules, unchanged):
                e["verified_through"] = revision
    if action == "revision.workspace_organize":
        keep = {g["name"] for g in rules["groups"]}
        for index, g in enumerate(previous["groups"]):
            if g["name"] not in keep:
                removed.append(dict(token=_token(revision, index), source=parent, revision=revision,
                                    index=index, name=g["name"], core=g["core"], time=moment,
                                    x_sites=g.get("x_sites") or int(bool(g.get("x1"))),
                                    count=len(g["assignments"])))
    if summary and (signature := summary.get("formula")) and not source:
        previous_history = history_for(db, parent) if parent else {}
        matched = [g for g in rules["groups"] if drawing_key(g) == signature]
        if not matched:
            matched = [g for g in previous["groups"] if drawing_key(g) == signature]
        name = matched[0]["name"] if len(matched) == 1 else None
        for r in summary["rows"]:
            key, kind = r["id"], r["status"]
            if kind not in ("excluded", "undo", "automatic", "selected", "undecided", "unmatched"):
                continue
            aliases = _aliases(history.get(key, {}), signature)
            # Replaying the same exclusion does not make it a new decision.
            if kind == "excluded" and any(e["id"] == key and e["formula"] in aliases
                                         and e["disposition"] == kind for e in events):
                continue
            if kind in ("automatic", "selected", "undo"):
                events = [e for e in events if not (e["id"] == key and e["formula"] in aliases
                                                    and e["disposition"] == "undo")]
            if kind in ("excluded", "undo"):
                earlier = previous_history.get(key, {})
                origin = ("匹配预览" if kind == "excluded" else
                          "核对页调整" if earlier.get("review_only") else
                          "批量拆分示例" if earlier.get("batch_source") else
                          "旧选择（来源待核对）" if earlier.get("origin_unverified") else "已选拆分示例")
                events.append(dict(token=_token(revision, r["line"], signature, kind), revision=revision,
                                   origin=origin, edited_group=name, source=parent,
                                   batch_source=earlier.get("batch_source") if kind == "undo" else None,
                                   manual_confirmation=earlier.get("manual_confirmation") if kind == "undo" else None,
                                   **({"review_only": True} if kind == "undo" and earlier.get("review_only") else {}),
                                   id=key, line=r["line"], disposition=kind, time=moment, formula=signature,
                                   group=name, previous=_owners(previous, key), retained=_owners(rules, key)))
    return dict(events=events, removed=removed) if events or removed else {}


def evidence(db, project, revision, rules, records, history=None):
    batch = rules["batch_id"]
    state = _payload(db, project, batch, revision)
    events = state.get("events", [])
    if history is None:
        history = history_for(db, revision)
    deferred = deferred_for(db, project, batch, revision)
    known = {(e["line"], e["disposition"], e["formula"]) for e in events}
    signatures = {g["name"]: drawing_key(g) for g in rules["groups"]}
    for r in records:
        if r.get("problems") or r.get("status") == "invalid":
            continue
        key, line = r["id"], r["line"]
        item = history.get(key, {})
        old = deferred.get(key, {})
        missing = [("excluded", sig) for sig in sorted(excluded_drawings(item))]
        if old.get("line") == line and old.get("disposition") in ("excluded", "undo"):
            missing.append((old["disposition"], old.get("formula")))
        for kind, sig in missing:
            if any((line, kind, a) in known for a in _aliases(item, sig)):
                continue
            known.add((line, kind, sig))
            events.append(dict(token=_token(revision, line, sig, kind), revision=None,
                               line=line, id=key, disposition=kind, time=None, formula=sig,
                               group=None, previous=None, retained=None))
    for e in events:
        aliases = _aliases(history.get(e["id"], {}), e["formula"])
        targets = [name for name, sig in signatures.items() if sig in aliases]
        if not targets and e.get("edited_group") in signatures:
            targets = [e["edited_group"]]
        e["target"] = targets[0] if len(targets) == 1 else None
        # Withdrawing the last example can empty a drawing. Only this very
        # revision, and only its own recorded parent, may bring it back.
        e["bring_back"] = bool(e["disposition"] == "undo" and e["revision"] == revision
                               and e.get("source") and e["group"] and e["group"] not in signatures and not targets)
        current = e.pop("verified_through", e["revision"]) == revision
        e["same"] = e["bring_back"] or bool(current and e["target"] and signatures[e["target"]] == e["formula"])
    return dict(exceptions=sorted(events, key=lambda e: e["line"]), removed_formulas=state.get("removed", []))


class Recover(Strict):
    tokens: list[str] = Field(min_length=1, max_length=1000)


class RenameFormula(Strict):
    group: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=100)


class RestoreFormula(Strict):
    token: str = Field(pattern="^[a-f0-9]{64}$")
    name: str | None = Field(None, min_length=1, max_length=100)


def _check_name(rules, name):
    if not name.isprintable() or any(g["name"].casefold() == name.casefold() for g in rules["groups"]):
        raise HTTPException(409, "通式名称重复或不可用，请另取名称。")


def _release(item, signature):
    keep = {k: item[k] for k in ("drawing", "chosen", "before", "batch_source", "manual_confirmation", "review_only") if k in item and item.get("chosen")}
    return {**keep, **_exceptions(item, release=signature)}


def _proof(record, group, parts):
    one = {**group, "assignments": {record["id"]: parts}}
    trace = input_assignment_trace(record, {"groups": [one]})
    return (trace["status"] == "rebuilt" and len(trace["assignments"]) == 1 and
            not trace["assignments"][0]["missing_sites"])


def _available(group):
    return (_eligible(group) and not any(group.get(k) for k in
            ("attachment", "positions", "partial_evidence")))


def _trial(group, rows, history):
    return catalog(dict(formula=_formula(group), records=rows, history=history, protected=[],
                        pins=group.get("pins"), check_cut_preference=True), keep_equivalent_choices=True, review_saved=True)


def _choices(trial):
    options = defaultdict(list)
    for f in trial["families"]:
        for option in f["options"]:
            for key, parts in option["assignments"].items():
                options[key].append(parts)
    return options


def _rematch(group, events, rows, history, draft, updates, pending, closed):
    trial = _trial(group, [rows[e["line"]] for e in events], history)
    choices = _choices(trial)
    failures = {p["id"]: p for p in trial["pending"]}
    for event in events:
        row = rows[event["line"]]
        key = row["id"]
        signature = drawing_key(group)
        options = choices[key]
        parts = trial["auto"].get(key)
        old = event["previous"] or []
        lesson = (event["disposition"] == "undo" and event["same"] and len(old) == 1
                  and old[0]["name"] == group["name"])
        if lesson:
            expected = combo_key(old[0]["parts"])
            exact = [p for p in options + ([parts] if parts is not None else []) if combo_key(p) == expected]
            lesson = len(exact) == 1
            parts = exact[0] if lesson else None
        if parts is not None and not _proof(row, group, parts):
            parts = None
            lesson = False
        previous = _owners(draft, key)
        change = dict(line=row["line"], id=key, before=[v["name"] for v in previous],
                      after=[v["name"] for v in previous], result="kept", token=event["token"])
        item = _release(history.get(key, {}), event["formula"])
        if parts is not None and (not previous or lesson):
            for g in draft["groups"]:
                g["assignments"].pop(key, None)
            group["assignments"][key] = parts
            if lesson:
                before = None
                if previous:
                    owner = next(g for g in draft["groups"] if g["name"] == previous[0]["name"])
                    before = dict(previous[0], formula=_formula(owner))
                item.update(drawing=signature, chosen=list(combo_key(parts)), before=before)
                for field in ("batch_source", "manual_confirmation", "review_only"):
                    if event.get(field):
                        item[field] = event[field]
            change.update(result="restored" if lesson else "matched", after=[group["name"]],
                          reason="原示例与本版候选逐项一致，已复核切法。" if lesson else "重新匹配并核实唯一取值。")
        elif previous:
            change.update(reason="保留已有归属，不替换现有取值。")
        else:
            failure = failures.get(key, {})
            reason = ("存在多个候选或需确认切口，请选择拆分方式。" if options else
                      failure.get("reason") or "无法验证原取值，请回到通式设计重新核对。")
            pending[key] = dict(line=row["line"], formula=signature, reason=reason,
                                disposition="undecided" if options else "unmatched",
                                code=failure.get("code", "ambiguous" if options else "prior_unresolved"),
                                choices=len(options))
            change.update(result="pending", reason=reason)
        updates[key] = item or None
        closed.append(event["token"])
        yield change


def install(api, edits, current):
    root = "/api/projects/{project}/revisions/{revision}/workspace"

    def basis(project, revision, user):
        source, rules, records, prior, _ = edits.snapshot(project, revision, user)
        if source.reviewed_at:
            raise HTTPException(409, "已审核稿请先创建可编辑副本。")
        with edits.store.connection() as db:
            history = history_for(db, revision)
            decisions = decisions_for(db, revision)
            saved = evidence(db, project, revision, rules, records, history)
        protected = set(drawing_context(rules, decisions, history)["protected"])
        draft = deepcopy(rules)
        draft["parent_id"] = revision

        def preview(action, changes, reason, *, teaching=None, **recovery):
            draft["reason"] = reason
            normalize_evidence(draft)
            outcome = calculate(records, draft, [], lambda _: None, alignment=edit_alignment(rules, draft, prior))
            affected = {r["id"] for r in changes if r["result"] in ("matched", "restored")}
            if not affected <= set(outcome["verified_ids"]) or set(prior["verified_ids"]) - set(outcome["verified_ids"]):
                raise HTTPException(409, "整稿复核发现无法还原的变更，原有归属已保留。")
            impact = summarize_change(rules, draft, prior, outcome, len(records), force=True, records=records)
            plan = dict(rules=draft, outcome=outcome, summary=impact, teaching=teaching, recovery=recovery)
            owner = edits.commits.owner(project, revision, user, "changes")
            ticket = edits.commits.put(owner, source, "revision.workspace_"+action, {"strict": plan})
            return dict(ticket, changes=changes)
        return draft, records, history, saved, protected, preview

    @api.post(root+"/assignments/recover")
    def recover(project: str, revision: str, body: Recover, user=Depends(current)):
        draft, records, history, saved, protected, preview = basis(project, revision, user)
        selected = set(body.tokens)
        events = [e for e in saved["exceptions"] if e["token"] in selected]
        if len(events) != len(body.tokens) or len({e["line"] for e in events}) != len(events):
            raise HTTPException(409, "记录已变化或重复。每个编号一次只选择一个对应通式。")
        # Older undo records have no provenance. Consult their own source
        # revision only, and bind to its exact drawing and saved cut.
        pending = defaultdict(list)
        for event in events:
            if (event["disposition"] == "undo" and event.get("source") and len(event.get("previous") or ()) == 1
                    and not any(event.get(k) for k in ("manual_confirmation", "batch_source", "review_only"))):
                pending[event["source"]].append(event)
        if pending:
            with edits.store.connection() as db:
                for source, related in pending.items():
                    if not _rules(db, project, draft["batch_id"], source)["groups"]:
                        continue
                    original = history_for(db, source)
                    for event in related:
                        item = original.get(event["id"], {})
                        if (item.get("review_only") and item.get("drawing") == event["formula"]
                                and item.get("chosen") == list(combo_key(event["previous"][0]["parts"]))):
                            event["review_only"] = True
        groups = {g["name"]: g for g in draft["groups"]}
        rows = {r["line"]: r for r in records if not r["problems"]}
        queues = defaultdict(list)
        returning = {}
        if len(groups) < 1000 and any(e["bring_back"] for e in events):
            with edits.store.connection() as db:
                parent = db.execute("SELECT parent_id FROM revisions WHERE id=? AND project_id=? AND batch_id=?",
                                    (revision, project, draft["batch_id"])).fetchone()[0]
                previous_rules = _rules(db, project, draft["batch_id"], parent)
            for g in previous_rules["groups"]:
                if _available(g) and g["name"] not in groups:
                    returning[g["name"]] = dict(g, assignments={})
        closed, changes, updates, pending = [], [], {}, {}
        for e in events:
            row, key = rows.get(e["line"]), e["id"]
            group = groups.get(e["target"])
            if e["bring_back"]:
                candidate = returning.get(e["group"])
                if (candidate and e["source"] == parent and drawing_key(candidate) == e["formula"]):
                    group = candidate
            previous = _owners(draft, key)
            names = [v["name"] for v in previous]
            item = history.get(key, {})
            if not row or row["id"] != key:
                reason = "原始行或编号不一致，请核对输入。"
            elif key in protected:
                reason = "锁定或受保护的编号，已保留。"
            elif not group or not _available(group):
                reason = "原通式已移出或无法唯一定位，请恢复通式或重新试算。"
            elif e["disposition"] == "excluded" and e["formula"] not in excluded_drawings(item):
                reason = "排除凭据缺失，请从通式设计重新匹配。"
            elif drawing_key(group) in excluded_drawings(_release(item, e["formula"])):
                reason = "本通式另有排除决定，先核对该决定。"
            elif previous and (not e["same"] or previous != e["retained"] or e["disposition"] == "excluded"):
                reason = "保留当前归属及人工决定。"
                if e["disposition"] == "excluded":
                    updates[key] = _release(item, e["formula"]) or None
                    closed.append(e["token"])
                    reason += "仅取消本次排除。"
            else:
                queues[group["name"]].append(e)
                continue
            changes.append(dict(id=key, line=e["line"], token=e["token"], before=names, after=names,
                                reason=reason, result="kept" if e["token"] in closed else "blocked"))
        touched = set()
        for name, queue in queues.items():
            if name in returning:
                draft["groups"].append(returning[name])
                groups[name] = returning[name]
                touched.add(name)
            for change in _rematch(groups[name], queue, rows, history, draft, updates, pending, closed):
                if change["result"] == "restored":
                    touched.update(change["before"])
                changes.append(change)
        draft["groups"] = [g for g in draft["groups"] if g["assignments"] or g["name"] not in touched]
        if len(draft["groups"]) > 1000:
            raise HTTPException(409, "恢复后通式数量超出上限，请先整理通式。")
        draft["scheme"] = "unique" if len(draft["groups"]) == 1 else "grouped"
        changes.sort(key=lambda c: c["line"])
        if not closed:
            return dict(changes=changes, preview_id=None)
        return preview("recover", changes, f"复核排除与撤回记录，处理 {len(closed)} 条",
                       teaching=updates, pending=pending, closed=closed)

    @api.post(root+"/variables/rename-formula")
    def rename_formula(project: str, revision: str, body: RenameFormula, user=Depends(current)):
        draft, records, _, _, _, preview = basis(project, revision, user)
        group = next((g for g in draft["groups"] if g["name"] == body.group), None)
        if not group:
            raise HTTPException(409, "通式已变化，请重新选择。")
        _check_name(draft, body.name)
        changes = [dict(line=r["line"], id=r["id"], before=[body.group], after=[body.name], result="renamed")
                   for r in records if not r["problems"] and r["id"] in group["assignments"]]
        group["name"] = body.name
        return preview("rename_formula", changes, ("通式改名 "+body.group+" → "+body.name)[:200])

    @api.post(root+"/variables/restore-formula")
    def restore_formula(project: str, revision: str, body: RestoreFormula, user=Depends(current)):
        draft, records, history, saved, protected, preview = basis(project, revision, user)
        event = next((e for e in saved["removed_formulas"] if e["token"] == body.token), None)
        if not event or len(draft["groups"]) >= 1000:
            raise HTTPException(409, "无法定位已移出的通式，或通式数量已达上限。")
        name = body.name or event["name"]
        _check_name(draft, name)
        with edits.store.connection() as db:
            original = _rules(db, project, draft["batch_id"], event["source"])
            original_history = history_for(db, event["source"])
        old = next((g for g in original["groups"] if g["name"] == event["name"] and g["core"] == event["core"]), None)
        if not old or not _available(old) or any(same_formula(old, g) for g in draft["groups"]):
            raise HTTPException(409, "通式已存在、含独立限制或原始证据不足，不能直接恢复。")
        group = dict(old, name=name, assignments={})
        signature = drawing_key(group)
        changes, pending, teaching = [], {}, {}
        candidates = []
        for r in records:
            key = r["id"]
            if r["problems"] or key not in old["assignments"]:
                continue
            names = [v["name"] for v in _owners(draft, key)]
            entry = dict(line=r["line"], id=key, before=names, after=names, result="kept")
            if key in protected:
                entry["reason"] = "已锁定或受保护，保留现有决定。"
            elif names or history.get(key, {}).get("chosen"):
                entry["reason"] = "已有归属或较新的人工决定，保留现有取值。"
            elif signature in excluded_drawings(history.get(key, {})):
                entry["reason"] = "本通式已排除，继续保留例外。"
            else:
                candidates.append(r)
            changes.append(entry)
        by_id = {c["id"]: c for c in changes}
        if candidates:
            trial = _trial(group, candidates, history)
            options = _choices(trial)
            for r in candidates:
                key = r["id"]
                parts = old["assignments"][key]
                exact = combo_key(parts)
                auto = trial["auto"].get(key)
                proven = (auto is not None and combo_key(auto) == exact or
                          sum(combo_key(p) == exact for p in options[key]) == 1)
                if proven and _proof(r, group, parts):
                    group["assignments"][key] = parts
                    by_id[key].update(after=[name], result="restored", reason="原取值、重新匹配候选与回拼一致。")
                    lesson = original_history.get(key, {})
                    if lesson.get("drawing") == signature and lesson.get("chosen") == list(exact):
                        teaching[key] = {**_exceptions(history.get(key, {})), "drawing": signature,
                                         "chosen": list(exact), "before": lesson.get("before")}
                        for field in ("batch_source", "manual_confirmation", "review_only"):
                            if lesson.get(field):
                                teaching[key][field] = lesson[field]
                else:
                    reason = "原取值未能复现，请重新核对拆分。"
                    by_id[key].update(result="pending", reason=reason)
                    pending[key] = dict(line=r["line"], disposition="undecided" if options[key] else "unmatched",
                                        choices=len(options[key]), reason=reason, code="prior_unresolved",
                                        formula=signature)
        draft["groups"].insert(event["index"], group)
        draft["scheme"] = "grouped"
        return preview("restore_formula", changes, "恢复单张通式 "+name, restored=body.token,
                       pending=pending, teaching=teaching)
