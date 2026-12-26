"""Short-lived edit previews and durable receipts for Stage 1.

A preview belongs to a single project, parent, caller, endpoint and source.
The database's write transaction serializes competing commits. No database
connection or cross-project mutex is held while the caller considers a change.
"""
from dataclasses import dataclass
from threading import Lock

from . import structure_locks
from markush.agents.providers import workbuddy_sdk
from markush.linked_r_batch import CHAIN_AI_JOB, CHAIN_AI_SETTING
from .changes import Stage1Conflict
from .decisions import check_plan_constraints, decisions_for
from markush.storage import saved_manuscript, decode, encode, enqueue, fingerprint, now, save_revision, uid

PREVIEW_TTL = 900
PREVIEWS_PER_MEMBER = 8  # one user in one project, across endpoints and revisions
PREVIEWS_PER_USER = 16
PREVIEWS_PER_PROJECT = 16
PREVIEWS_TOTAL = 32
EXPIRED = "预览已失效，请返回编辑并重新核对。"


@dataclass(frozen=True)
class Source:
    parent_digest: str
    reviewed_at: int | None
    records_digest: str
    coverage_digest: str
    total_job: str | None = None
    assisted: bool = False
    total_digest: str | None = None
    ai_job: str | None = None
    ai_digest: str | None = None
    drawing_job: str | None = None
    drawing_digest: str | None = None
    scope_generation: str | None = None

    @classmethod
    def capture(cls, row, records, coverage, *, total=None, assisted=False, ai=None):
        return cls(parent_digest=fingerprint(row["data"]), reviewed_at=row["reviewed_at"],
                   records_digest=fingerprint(encode(records)),
                   coverage_digest=fingerprint(coverage["id"] + ":" + coverage["result"]),
                   scope_generation=coverage["scope_generation"] if "scope_generation" in coverage.keys() else None,
                   total_job=total["id"] if total else None, assisted=assisted,
                   total_digest=fingerprint(total["result"]) if total else None,
                   ai_job=ai["id"] if ai else None, ai_digest=fingerprint(ai["result"]) if ai else None)


def completed_coverage(db, project, revision):
    job = db.execute("""SELECT id,result,(SELECT generation FROM stage1_scope_progress WHERE revision_id=jobs.target)
                        AS scope_generation FROM jobs
                        WHERE project_id=? AND target=? AND kind='coverage' AND status='done'""",
                     (project, revision)).fetchone()
    if not job or not job["result"]:
        raise Stage1Conflict("请等待当前草稿核算完成。")
    return job


@dataclass(frozen=True)
class Preview:
    owner: tuple
    source: Source
    action: str
    expires: float
    plans: dict
    ai_result: dict | None


class Stage1Commits:
    def __init__(self, store, worker, access, scoped, editable, total_job, evidence_rows, clock):
        self.store, self.worker = store, worker
        self.access, self.scoped = access, scoped
        self.editable, self.total_job, self.clock = editable, total_job, clock
        self.evidence_rows = evidence_rows
        self.previews = {}
        self.lock = Lock()

    @staticmethod
    def owner(project, revision, user, endpoint, total_job=None, assisted=False):
        return project, revision, user["id"], endpoint, encode([total_job, assisted])

    def _purge_expired(self):
        # Called under the cache lock. Neither looking up nor retrying extends the TTL.
        instant = self.clock()
        for key, preview in list(self.previews.items()):
            if preview.expires <= instant:
                del self.previews[key]
        return instant

    def _purge_obsolete(self, db):
        """A different batch or head invalidates all plans built on that source."""
        with self.lock:
            if len(self.previews) < PREVIEWS_PER_MEMBER:
                return
            pending = dict(self.previews)
        # Read at most 32 project heads outside the mutex. Never evict a ticket
        # created after this snapshot, even if its project has just changed.
        projects = tuple({entry.owner[0] for entry in pending.values()})
        keys = ",".join("?" for _ in projects)
        heads = {row["id"]: row for row in db.execute(
            f"SELECT id,head_id,batch_id,deleted_at FROM projects WHERE id IN ({keys})", projects)}
        with self.lock:
            for token, entry in pending.items():
                project, revision = entry.owner[:2]
                row = heads.get(project)
                if row is None or self.previews.get(token) is not entry:
                    continue
                batch = next(iter(entry.plans.values()))["rules"].get("batch_id")
                if row["deleted_at"] is not None or row["head_id"] != revision or row["batch_id"] != batch:
                    del self.previews[token]

    def _remember(self, owner, source, action, plans, ai_result):
        project, actor = owner[0], owner[2]
        with self.lock:
            instant = self._purge_expired()
            # A bounded insertion-ordered scan avoids secondary indices that can
            # drift on expiration, successful saves or rejected submissions.
            own = []
            by_project = by_actor = 0
            for key, preview in self.previews.items():
                same_project = preview.owner[0] == project
                same_actor = preview.owner[2] == actor
                by_project += same_project
                by_actor += same_actor
                if same_project and same_actor:
                    own.append(key)
            if (len(own) >= PREVIEWS_PER_MEMBER or by_actor >= PREVIEWS_PER_USER
                    or by_project >= PREVIEWS_PER_PROJECT or len(self.previews) >= PREVIEWS_TOTAL):
                if not own:
                    raise Stage1Conflict("预览暂时繁忙，请保留当前编辑，稍后重试。")
                del self.previews[own[0]]
            token = uid()
            self.previews[token] = Preview(owner, source, action, instant + PREVIEW_TTL, plans, ai_result)
            return token

    def _lookup(self, owner, token):
        with self.lock:
            self._purge_expired()
            preview = self.previews.get(token)
            return preview if preview and preview.owner == owner else None

    def discard(self, project, actor, token):
        """Forget only the caller's abandoned in-memory ticket, never its receipt."""
        with self.lock:
            preview = self.previews.get(token)
            if preview and preview.owner[0] == project and preview.owner[2] == actor:
                del self.previews[token]

    def put(self, owner, source, action, plans, *, ai_result=None):
        project, revision = owner[:2]
        user = {"id": owner[2]}
        with self.store.connection() as db:
            db.execute("BEGIN")
            self.access(db, project, user)
            decisions = decisions_for(db, revision)
            locks = structure_locks.for_revision(db, revision)
            from markush.claims.manuscript import preview_edits
            batch = next(iter(plans.values()))["rules"]["batch_id"]
            serial, manual = saved_manuscript(db, project, batch, revision) if revision else (0, {})
            if manual:
                records = decode(self.scoped(db, "batches", project, batch)["records"])
            if decisions:
                previous = decode(self.scoped(db, "revisions", project, revision)["data"])
        for plan in plans.values():
            check_plan_constraints(previous if decisions else None, plan, decisions)
            plan["manuscript_serial"] = serial
            if manual:
                impact = preview_edits(plan, records, decisions, manual, self.store.root)
                plan["summary"]["manuscript"] = impact
                if impact["affected"]:
                    plan["summary"]["requires_confirmation"] = True
            if reason := structure_locks.conflict([*locks, *plan.get("structure_add", [])], plan["rules"]["groups"]):
                plan["summary"].setdefault("blocked_reasons", []).append(reason)
                plan["summary"]["requires_confirmation"] = True
            if plan.get("auto_chain") and (self.store.root / CHAIN_AI_SETTING).is_file() and workbuddy_sdk.available():
                plan["summary"]["can_request_chain"] = True
            blocked = plan["summary"].get("blocked_reasons")
            if blocked and owner[3] == "changes":
                raise Stage1Conflict(" ".join(blocked))
        # Computing a plan's impact can outlive membership. Do not issue a
        # ticket or return excerpts from the manual text to a former member.
        with self.store.connection() as db:
            self._purge_obsolete(db)
            self.access(db, project, user)
            token = self._remember(owner, source, action, plans, ai_result)
        return {"preview_id": token, **{k: v["summary"] for k, v in plans.items()}}

    def submit(self, project, revision, user, source, action, plan, *, ai_result=None):
        owner = self.owner(project, revision, user, "changes")
        preview = self.put(owner, source, action, {"strict": plan}, ai_result=ai_result)
        if plan["summary"]["requires_confirmation"]:
            raise Stage1Conflict({
                **preview, "code": "stage1_confirmation_required",
                "apply_path": f"/projects/{project}/revisions/{revision}/changes/apply",
            })
        return self.commit(owner, user, preview["preview_id"], "strict", False)

    def _verify(self, db, project, revision, user, source, rules):
        if source.drawing_job:
            trial = self.scoped(db, "jobs", project, source.drawing_job)
            if (trial["kind"] != "stage1_draw" or trial["target"] != rules["batch_id"]
                    or trial["status"] != "done" or not trial["result"]
                    or fingerprint(trial["payload"] + ":" + trial["result"]) != source.drawing_digest):
                raise Stage1Conflict("整批拆分预览已更新，请重新核对。")
        if revision is None and source.drawing_job:
            current = self.access(db, project, user)
            records = decode(self.scoped(db, "batches", project, rules["batch_id"])["records"])
            if (current["head_id"] or rules["parent_id"] or current["batch_id"] != rules["batch_id"]
                    or fingerprint(encode(records)) != source.records_digest):
                raise Stage1Conflict("当前批次或基础稿已变化，请重新预览。")
            return records
        _, records = self.editable(db, project, revision, user)
        parent = self.scoped(db, "revisions", project, revision)
        coverage = completed_coverage(db, project, revision)
        if (parent["reviewed_at"] != source.reviewed_at or fingerprint(parent["data"]) != source.parent_digest
                or fingerprint(encode(records)) != source.records_digest
                or fingerprint(coverage["id"] + ":" + coverage["result"]) != source.coverage_digest
                or coverage["scope_generation"] != source.scope_generation
                or rules["parent_id"] != parent["id"] or rules["batch_id"] != parent["batch_id"]):
            raise Stage1Conflict("草稿、核验依据或审核状态已变更，请重新核对。")
        self.evidence_rows(db, project, rules.get("case_evidence_ids", ()), "case")
        self.evidence_rows(db, project, rules.get("support_evidence_ids", ()), "support")
        if source.total_job is not None:
            latest = self.total_job(db, project, revision, source.assisted)
            if (not latest or latest["id"] != source.total_job or latest["status"] != "done"
                    or not latest["result"] or fingerprint(latest["result"]) != source.total_digest):
                raise Stage1Conflict("单一通式结果已更新，请重新核对。")
        if source.ai_job is not None:
            latest = self.scoped(db, "jobs", project, source.ai_job)
            if (latest["status"] != "done" or latest["target"] != revision or not latest["result"]
                    or fingerprint(latest["result"]) != source.ai_digest):
                raise Stage1Conflict("归类建议已更新，请重新核对。")
        return records

    def commit(self, owner, user, token, choice, confirmed, *, allow_external=False):
        project, revision, actor, endpoint, source_key = owner
        if actor != user["id"]:
            raise Stage1Conflict(EXPIRED)
        entry = self._lookup(owner, token)
        plan = entry.plans.get(choice) if entry else None
        if plan:
            rule_hash = fingerprint(encode(plan["rules"]))
            outcome_hash = fingerprint(encode(plan["outcome"]))
            start_chain = (allow_external is True and plan.get("auto_chain") and (self.store.root / CHAIN_AI_SETTING).is_file()
                           and workbuddy_sdk.available())
        with self.store.connection(write=True) as db:
            self.access(db, project, user)
            receipt = db.execute("""SELECT project_id,parent_id,actor,endpoint,source,choice,response
                                    FROM stage1_change_receipts WHERE preview_id=?""", (token,)).fetchone()
            if receipt and (tuple(receipt)[:5] == owner or
                            (revision is None and endpoint == "drawing_first" and receipt["project_id"] == project
                             and tuple(receipt)[2:5] == owner[2:])):
                if receipt["choice"] != choice:
                    raise Stage1Conflict("该次预览已保存，不能更改选择。")
                return decode(receipt["response"])
            # Hashing and waiting for a writer may outlive or recycle the ticket.
            # A durable matching receipt above remains replayable in either case.
            if not entry or self._lookup(owner, token) is not entry:
                raise Stage1Conflict(EXPIRED)
            if plan and plan["summary"].get("blocked_reasons"):
                raise Stage1Conflict(" ".join(plan["summary"]["blocked_reasons"]))
            if (not plan or plan["summary"].get("unchanged")
                    or (plan["summary"]["requires_confirmation"] and not confirmed)):
                raise Stage1Conflict("请先查看变化并明确选择要保存的方案。")
            rules = plan["rules"]
            records = self._verify(db, project, revision, user, entry.source, rules)
            if revision:
                if saved_manuscript(db, project, rules["batch_id"], revision)[0] != plan["manuscript_serial"]:
                    raise Stage1Conflict("预览后人工正文已有更新，请重新预览受影响的段落。")
            result = save_revision(db, project, actor, rules, records, [], entry.action, outcome=plan["outcome"],
                                   decision_change=plan.get("decision_change"), lock_proof=plan.get("lock_proof"),
                                   teaching=plan.get("teaching"), structure_add=plan.get("structure_add"),
                                   structure_release=plan.get("structure_release"), recovery=plan.get("recovery"))
            target = result["revision_id"]
            if entry.action=="revision.save" and revision and not entry.source.reviewed_at:
                from markush.substituents.drawing.scratch import inherit_title_edit
                inherit_title_edit(db, project, actor, rules["batch_id"], revision, target, records)
            if (entry.action.startswith(("assignment.", "structure.")) and entry.source.scope_generation
                    and plan["outcome"].get("draft_scope", {}).get("continuation")):
                from markush.claims.scope_progress import inherit_decision_progress
                inherit_decision_progress(db, project, revision, target, entry.source.scope_generation)
            if start_chain:
                result["chain_ai_job_id"] = enqueue(db, project, CHAIN_AI_JOB, target,
                                                     {"group": plan["summary"]["group"], "allow_external": True,
                                                      "actor": actor, "batch_id": rules["batch_id"]},
                                                     CHAIN_AI_JOB + ":" + target)
            if entry.ai_result is not None:
                applied = {**entry.ai_result, "revision_id": target}
                db.execute("UPDATE jobs SET result=? WHERE id=?", (encode(applied), entry.source.ai_job))
            # A first drawing has no preceding revision. Its receipt is anchored
            # to the created root and identified by its distinct endpoint and batch.
            db.execute("""INSERT INTO stage1_change_receipts
                          (preview_id,project_id,parent_id,actor,endpoint,source,choice,rule_digest,outcome_digest,
                           confirmed,response,created) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                       (token, project, revision or target, actor, endpoint, source_key, choice, rule_hash,
                        outcome_hash, int(confirmed), encode(result), now()))
        with self.lock:
            self.previews.pop(token, None)
        self.worker.wake.set()
        if result.get("chain_ai_job_id"):
            self.worker.assist_wake.set()
        return result
