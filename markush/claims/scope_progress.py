"""Bounded, resumable audits of the written domain of an immutable Stage 1 revision."""
from dataclasses import dataclass, field
import zlib

from markush.revisions.changes import Stage1Conflict

from .outline import stage1_draft
from markush.exports.drafts import stage1_claim_body
from markush.revisions.assessments import assessment_identity
from .scope_audit import audit_stage1_scope
from .text_audit import rendered_digest
from markush.revisions.validation import current_validation, scope_status
from markush.storage import decode, digest, encode, now, uid

# Each request is one short, interruptible unit of work. Only the server
# creates proofs. A client can name the old digest, never supply product keys.
SLICE_LIMIT = 1600
SLICE_SECONDS = 3.0
MAX_PROOFS = 50000
MAX_BYTES = 24 * 1024 * 1024


@dataclass
class Evidence:
    products: dict = field(default_factory=dict)
    children: dict = field(default_factory=dict)
    hits: int = 0

    @property
    def seconds(self):
        return SLICE_SECONDS

    @property
    def size(self):
        return len(self.products)+len(self.children)

    @property
    def full(self):
        return self.size >= MAX_PROOFS

    def pack(self):
        raw = encode([self.products,self.children]).encode()
        if len(raw)>MAX_BYTES:
            raise Stage1Conflict("本稿结构数据达到续算容量上限，保留上次已核结果。")
        return zlib.compress(raw,1)


def load(db, revision, assessment):
    row = db.execute("""SELECT evidence, evidence_digest FROM stage1_scope_progress
                        WHERE revision_id=? AND assessment_key=?""", (revision,assessment.key)).fetchone()
    if not row:
        return Evidence()
    blob = row["evidence"]
    if digest(blob)!=row["evidence_digest"]:
        raise Stage1Conflict("续算记录校验失败，未继续使用。")
    try:
        products,children = decode(zlib.decompress(blob))
        return Evidence(products,children)
    except (ValueError,TypeError,zlib.error) as exc:
        raise Stage1Conflict("续算记录不完整，未继续使用。") from exc


def can_resume(scope):
    return (scope.get("work_limited") and not scope.get("complete")
            and "capacity" not in scope.get("stop_reasons",())
            and not scope.get("failed_combinations"))


def advance(assessment, rules, records, evidence):
    result = assessment.result
    previous = result["draft_scope"]
    if not current_validation(result) or not can_resume(previous):
        raise Stage1Conflict("本稿没有可继续的范围核算，请刷新核验结果。")
    content = stage1_claim_body(rules,stage1_draft(rules),include_scope=True)
    validation = result["validation"]
    if rendered_digest(content)!=validation["render_digest"]:
        raise Stage1Conflict("成文内容已变化，请重新预检。")
    before = evidence.size
    scope = audit_stage1_scope(records,rules,[],content=content,claim_ranges=result["claim_ranges"],
                               limit=SLICE_LIMIT,memo=evidence,input_chirality=result.get("input_chirality"))
    # The first slice may be shorter than the original quick search. Preserve
    # its stronger lower bounds while accumulating independently verified tuples.
    old = {r["claim_id"]:r for r in previous["claim_checks"]}
    behind = any(row["checked_combinations"]<old[row["claim_id"]]["checked_combinations"]
                 or row["extra_count"]<old[row["claim_id"]]["extra_count"] for row in scope["claim_checks"])
    if (behind or scope["extra_count"]<previous["extra_count"]
            or not set(previous["covered_ids"])<=set(scope["covered_ids"])):
        if scope["complete"] or not can_resume(scope):
            raise Stage1Conflict("续算与上次核验的范围不一致，已保留原结果。")
        scope = previous
    if evidence.size==before and can_resume(scope):
        raise Stage1Conflict("本轮没有新增可核验的组合，已保留上次结果。")
    epoch = uid()
    scope["continuation"] = dict(generation=epoch,proofs=evidence.size,reused=evidence.hits,
                                 added=evidence.size-before,limit=MAX_PROOFS)
    result["draft_scope"] = scope
    validation["status"] = scope_status(result,validation["checks"],validation["issues"],content["text_audit"]["ok"])
    return epoch,encode(result),evidence.pack()


def persist(db, revision, key, epoch, raw, blob):
    db.execute("""INSERT INTO stage1_scope_progress
        (revision_id,assessment_key,generation,result,evidence,evidence_digest,updated) VALUES(?,?,?,?,?,?,?)
        ON CONFLICT(revision_id) DO UPDATE SET assessment_key=excluded.assessment_key,
        generation=excluded.generation,result=excluded.result,evidence=excluded.evidence,
        evidence_digest=excluded.evidence_digest,updated=excluded.updated""",
        (revision,key,epoch,raw,blob,digest(blob),now()))


def apply_statuses(db, project, items):
    """Show the same current or reviewed verdict in history and in both scheme cards.

    Restrict reads to continued versions. A stale assessment must not make an
    old version look verified, or trigger a full re-evaluation to render a list.
    """
    # Historical databases can be inspected in read-only mode before migration.
    if not items or db.execute("""SELECT COUNT(*) FROM sqlite_master WHERE type='table'
                                 AND name IN ('stage1_scope_progress','stage1_review_assessments')""").fetchone()[0] != 2:
        return
    condition, args = "", [project]
    if len(items) <= 100:
        condition = " AND r.id IN (" + ",".join("?" for _ in items) + ")"
        args.extend(items)
    for row in db.execute("""
        SELECT r.id,r.project_id,r.batch_id,r.data,j.id AS job_id,j.result,b.records,
               CASE WHEN r.reviewed_at IS NULL THEN p.assessment_key ELSE a.assessment_key END AS active_key,
               CASE WHEN r.reviewed_at IS NULL THEN json_extract(p.result,'$.validation.status')
                    ELSE json_extract(a.summary,'$.status') END AS verdict
        FROM stage1_scope_progress p JOIN revisions r ON r.id=p.revision_id
        JOIN jobs j ON j.target=r.id AND j.project_id=r.project_id AND j.kind='coverage' AND j.status='done'
        JOIN batches b ON b.id=r.batch_id AND b.project_id=r.project_id
        LEFT JOIN stage1_review_assessments a ON a.revision_id=r.id AND a.project_id=r.project_id
        WHERE r.project_id=? AND r.stage=1""" + condition, args):
        if row["id"] not in items or not row["verdict"]:
            continue
        job = dict(id=row["job_id"], result=row["result"])
        _, _, key = assessment_identity(row, job, row["records"])
        if key == row["active_key"]:
            items[row["id"]]["validation_status"] = row["verdict"]


def inherit_decision_progress(db, project, parent, target, generation):
    """Only an assignment decision may copy proofs, inside the revision commit transaction."""
    def snapshot(identifier):
        row = db.execute("""SELECT r.id,r.parent_id,r.project_id,r.batch_id,r.data,j.id AS job_id,j.result,b.records
                            FROM revisions r JOIN jobs j ON j.target=r.id AND j.project_id=r.project_id
                            JOIN batches b ON b.id=r.batch_id AND b.project_id=r.project_id
                            WHERE r.project_id=? AND r.id=? AND r.stage=1 AND r.reviewed_at IS NULL
                            AND j.kind='coverage' AND j.status='done'""", (project,identifier)).fetchone()
        if not row:
            raise Stage1Conflict("归属决定对应的核验记录已变化，请刷新。")
        _, _, key = assessment_identity(row, dict(id=row["job_id"], result=row["result"]), row["records"])
        rules = decode(row["data"])
        for field in ("parent_id", "reason"):
            rules.pop(field, None)
        return row, rules, key

    old, before, source_key = snapshot(parent)
    new, after, target_key = snapshot(target)
    progress = db.execute("""SELECT result, evidence, evidence_digest FROM stage1_scope_progress
                             WHERE revision_id=? AND assessment_key=? AND generation=?""",
                          (parent,source_key,generation)).fetchone()
    # Decision saves reuse the *entire* prior outcome, including its render
    # digest. Any change to the text, chemistry, batch or verdict invalidates it.
    if (not progress or before != after or new["parent_id"] != parent or old["batch_id"] != new["batch_id"]
            or old["records"] != new["records"] or progress["result"] != new["result"]
            or digest(progress["evidence"]) != progress["evidence_digest"]):
        raise Stage1Conflict("归属决定与原稿的范围核验依据不一致，请刷新并重新核对。")
    result = decode(new["result"])
    epoch = uid()
    result["draft_scope"]["continuation"]["generation"] = epoch
    persist(db, target, target_key, epoch, encode(result), progress["evidence"])

