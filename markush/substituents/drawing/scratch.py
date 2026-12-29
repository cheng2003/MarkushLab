"""Private, explicitly saved selections. No revision, teaching, model permission or approval."""
from typing import get_args

from markush.contracts import DesignMode, DrawingScratch
from markush.revisions.changes import Stage1Conflict
from markush.revisions.decisions import decisions_for
from .catalog import catalog_version, drawing_context, history_for, supports_batches
from markush.storage import decode, encode, enqueue, fingerprint, now, uid


def job_payload(formula, head, preference, rules_digest, records, context, *, pins=None, previous=None,
                local_retry=True, match_review=True, equivalent_paths=True):
    """Use the exact same cache identity on a fresh trial and on a verified rebind."""
    payload = dict(version=catalog_version(formula), formula=formula, expected_head=head,
                   check_cut_preference=preference, rules_digest=rules_digest, records=records, **context)
    if match_review and not formula.get("positions"):
        payload["match_review"] = 1
    # Invalidate only the affected calculation keys. Existing private drafts
    # still refer to their exact original job and candidate numbering.
    from markush.chemistry import molecule
    core = molecule(formula["core"])
    if local_retry and not pins and not formula.get("positions"):
        payload["local_retry"] = 1
    if core and any(not a.GetAtomicNum() and (a.GetDegree() > 1 or
            any(not n.GetAtomicNum() for n in a.GetNeighbors())) for a in core.GetAtoms()):
        from markush.chem.links import has_aromatic_port
        payload["joint_networks"] = 2 if has_aromatic_port(core) else 1
    if core and any(not a.GetAtomicNum() and a.GetDegree() == 1 and a.GetNeighbors()[0].IsInRing()
                    and a.GetBonds()[0].GetBondTypeAsDouble() == 2 for a in core.GetAtoms()):
        payload["ring_search"] = 1
    if any("@" in (r.get("key") or "") for r in records):
        payload["input_chirality"] = 1
        if equivalent_paths and not pins and payload.get("match_review") == 1:
            payload["equivalent_paths"] = 1
    if pins:
        payload["pins"] = pins
        # Distinguish a fresh trial from a pre-existing private selection.
        from markush.substituents.matching.site_equivalence import free_permutations
        if free_permutations(dict(formula, pins=pins)):
            payload["fold_unpinned"] = True
    if previous and head:
        from .catalog import matching_assignments, same_formula
        if context.get("protected"):
            owners = {}
            for g in previous["groups"]:
                for key, parts in g["assignments"].items():
                    if key in context["protected"]:
                        owners.setdefault(key, []).append((g, parts))
            # An exact old cut can explain a lock. Never use it as a new assignment.
            locked = {key: parts for key, items in owners.items() if len(items) == 1
                      for g, parts in items if parts and not g.get("partial_evidence", {}).get(key)
                      and not g.get("sub_definitions") and g.get("combinations") is None
                      and same_formula(g, formula)}
            if locked:
                payload["fragment_locks"] = locked
        preferred = matching_assignments(formula, previous["groups"], context, records=records)
        if preferred:
            payload["matching_assignments"] = preferred
    if previous and supports_batches(formula):
        from .batch import extension_sources
        sources = extension_sources(formula, previous["groups"])
        if sources:
            payload["extension_sources"] = sources
    return payload


def job_key(batch, payload):
    return "stage1_draw:"+batch+":"+fingerprint(encode(payload))


def _get(db, key):
    return db.execute("""SELECT * FROM stage1_drawing_scratch
        WHERE project_id=? AND actor=? AND batch_id=? AND parent_id=?""",key).fetchone()


def _saved_job(db, saved, job_id):
    job = db.execute("""SELECT payload,result,request_key FROM jobs WHERE id=? AND project_id=?
                     AND target=? AND status='done' AND kind='stage1_draw'""",
                     (job_id,saved["project_id"],saved["batch_id"])).fetchone()
    if not job or not job["result"] or fingerprint(job["payload"]+":"+job["result"])!=saved["drawing_digest"]:
        return None
    payload = decode(job["payload"])
    if payload.get("history") and payload["history"] != history_for(db, payload.get("expected_head")):
        return None
    if payload.get("version")==catalog_version(payload.get("formula", {})):
        return job


def _slot(head, mode):
    # parent_id is a private key, not a revision FK. Keep old manual keys intact.
    # Actual head checks, job identities and selections always use the real ID.
    parent = head or ""
    return parent if mode == "provided" else f"{parent}:{mode}"


def read(db,project,actor,batch,head,mode="provided"):
    saved = _get(db, (project,actor,batch,_slot(head, mode)))
    if not saved:
        return {"draft":None,"token":None}
    body = decode(saved["body"])
    if body["expected_head"]!=head or not _saved_job(db,saved,body["job_id"]):
        body = None
    return dict(draft=body,token=saved["token"],created=saved["created"])


def previous_formula(db, project, actor, batch, mode):
    """Recover only the chemical input of this actor's latest older scratch."""
    row = db.execute("""SELECT * FROM stage1_drawing_scratch
        WHERE project_id=? AND actor=? AND batch_id=?
          AND parent_id=coalesce(json_extract(body,'$.expected_head'),'') || ?
        ORDER BY created DESC, rowid DESC LIMIT 1""",
        (project, actor, batch, _slot(None, mode))).fetchone()
    if not row:
        return None
    body = decode(row["body"])
    job = _saved_job(db, row, body["job_id"])
    if not job:
        return None
    payload = decode(job["payload"])
    if payload["expected_head"] == body["expected_head"] and job["request_key"] == job_key(batch, payload):
        return dict(group=payload["formula"], pins=payload.get("pins", []), created=row["created"])


def _check_choices(body, trial):
    from .catalog import batch_sources, check_manual_ids
    sources = batch_sources(trial, body)
    selected = dict(body.individual)
    check_manual_ids(body, selected, sources)
    options = {k:{o["key"] for o in f["options"]} for f in trial["families"] for k in f["ids"]}
    excluded, undo = set(body.excluded_ids), set(body.undo_ids)
    suspended = set(body.suspended_manual_ids)
    if (len(suspended) != len(body.suspended_manual_ids) or not suspended <= excluded | undo
            or suspended.intersection(sources) or any(not selected.get(key) for key in suspended)):
        raise Stage1Conflict("暂存中暂停的手选必须对应已排除或撤回的单独选择。")
    if (len(selected)!=len(body.individual)
            or any(k not in options or (v and v not in options[k]) for k,v in body.individual)
            or (body.position and not any(r["id"]==body.position for r in trial["position_choices"]))
            or not excluded<=options.keys()|set(trial["auto_ids"])
            or not undo<=set(trial["undoable_ids"]) or len(excluded)!=len(body.excluded_ids)
            or len(undo)!=len(body.undo_ids)):
        raise Stage1Conflict("暂存的选择与本次试算不符。")


def write(db,project,actor,batch,body,trial,drawing_digest,mode="provided"):
    key = (project,actor,batch,_slot(body.expected_head, mode))
    saved = _get(db,key)
    if (saved["token"] if saved else None)!=body.previous_token:
        raise Stage1Conflict("另一窗口已暂存新选择。当前选择仍在这里，请先核对，未覆盖另一窗口。")
    _check_choices(body, trial)
    return _store(db, key, body, drawing_digest)


def _store(db, key, body, drawing_digest):
    token = uid()
    db.execute("""INSERT INTO stage1_drawing_scratch VALUES(?,?,?,?,?,?,?,?)
        ON CONFLICT(project_id,actor,batch_id,parent_id) DO UPDATE SET token=excluded.token,
        drawing_digest=excluded.drawing_digest, body=excluded.body, created=excluded.created""",
        (*key,token,drawing_digest,encode(body.model_dump(exclude={"previous_token"} if body.batches
                                                    else {"previous_token","batches"})),now()))
    return {"token":token}


def inherit_title_edit(db, project, actor, batch, parent, revision, records):
    """Only this editor's private draft, across a direct, title-only save."""
    rebound_jobs = {}
    for mode in get_args(DesignMode):
        _inherit_slot(db, project, actor, batch, parent, revision, records, mode, rebound_jobs)


def _inherit_slot(db, project, actor, batch, parent, revision, records, mode, rebound_jobs):
    saved = _get(db, (project, actor, batch, _slot(parent, mode)))
    destination = (project, actor, batch, _slot(revision, mode))
    if not saved or _get(db, destination):
        return
    rows = {r["id"]:r["data"] for r in db.execute(
        """SELECT id,data FROM revisions WHERE project_id=? AND batch_id=? AND stage=1
           AND reviewed_at IS NULL AND id IN (?,?)""", (project,batch,parent,revision))}
    if len(rows)!=2:
        return
    before, after = decode(rows[parent]), decode(rows[revision])
    # A first title save also materializes the previous effective scheme and
    # empty evidence. Any real scheme or evidence change still invalidates it.
    def comparable(rules):
        from markush.revisions.queries import revision_scheme
        return dict(rules, scheme=revision_scheme(rules),
                    groups=[{"partial_evidence": {}, **g} for g in rules["groups"]])
    if (before["title"]==after["title"] or
            dict(comparable(before), title=after["title"], parent_id=parent) != comparable(after)):
        return
    try:
        body = DrawingScratch.model_validate_json(saved["body"])
        job = _saved_job(db, saved, body.job_id)
        if not job or body.expected_head!=parent or body.previous_token is not None:
            return
        decisions = decisions_for(db, parent)
        previous = drawing_context(before, decisions, history_for(db, parent))
        current = drawing_context(after, decisions, history_for(db, revision))
        if decisions!=decisions_for(db, revision) or previous!=current:
            return
        payload = decode(job["payload"])
        formula, preference = payload["formula"], payload["check_cut_preference"]
        pins = payload.get("pins")
        # A title change must preserve the original search and candidate numbers.
        retry = payload.get("local_retry") == 1
        review = payload.get("match_review") == 1
        paths = payload.get("equivalent_paths") == 1
        expected = job_payload(formula, parent, preference, fingerprint(rows[parent]), records, previous,
                               pins=pins, previous=before, local_retry=retry, match_review=review, equivalent_paths=paths)
        strategy = {k:payload[k] for k in ("network_strategy", "network_focus") if k in payload}
        expected.update(strategy)
        if payload!=expected or job["request_key"]!=job_key(batch,expected):
            return
        rebound = job_payload(formula, revision, preference, fingerprint(rows[revision]), records, current,
                              pins=pins, previous=after, local_retry=retry, match_review=review, equivalent_paths=paths)
        rebound.update(strategy)
        trial = decode(job["result"])
        if trial.get("pins") != pins or any(trial[k]!=v for k,v in formula.items()):
            return
        if body.fragment_picks or body.fragment_redo:
            from markush.substituents.fragments.choices import build_book
            trial["_fragment_book"] = build_book(payload, trial)
        _check_choices(body, trial)
    except (KeyError, TypeError, ValueError, AttributeError, RuntimeError, Stage1Conflict):
        # An obsolete scratch must not prevent saving the actual revision.
        return
    # The catalog depends on the unchanged inputs above, not the human title.
    # Bind the exact cached result to the new revision without mutating the old
    # task or copying its approvals, private token or coverage disposition.
    key = job_key(batch, rebound)
    # Two modes may share the same immutable calculation, never their selections.
    job_id = rebound_jobs.get((key, body.job_id))
    if not job_id:
        if db.execute("SELECT 1 FROM jobs WHERE project_id=? AND request_key=?", (project,key)).fetchone():
            return
        job_id = enqueue(db, project, "stage1_draw", batch, rebound, key)
        db.execute("UPDATE jobs SET status='done',progress='已完成',result=? WHERE id=?", (job["result"],job_id))
        # Only a proven title-only rebind can inherit the original observation.
        saved_trace = db.execute("SELECT evidence FROM drawing_diagnostics WHERE job_id=?", (body.job_id,)).fetchone()
        if saved_trace:
            report = decode(saved_trace["evidence"])
            report.update(revision=revision, reused_from=body.job_id)
            db.execute("INSERT INTO drawing_diagnostics(job_id,evidence) VALUES(?,?)", (job_id, encode(report)))
        rebound_jobs[key, body.job_id] = job_id
    draft = body.model_copy(update=dict(expected_head=revision, job_id=job_id))
    _store(db, destination, draft, fingerprint(encode(rebound)+":"+job["result"]))
