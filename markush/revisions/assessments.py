"""Read-only assessment of an immutable Stage 1 coverage job and its review evidence."""
from collections import OrderedDict
from dataclasses import dataclass
from threading import Lock

from rdkit import rdBase

from . import validation as policy
from markush.storage import decode, digest, encode


def _sha(text):
    return digest(text.encode("utf-8"))


def assessment_identity(revision, job, records):
    """Identify the exact immutable inputs without recalculating an older assessment."""
    rules_digest = _sha(revision["data"])
    source_key = [revision["project_id"], revision["id"], revision["batch_id"], job["id"],
                  rules_digest, _sha(records), _sha(job["result"])]
    source_digest = _sha(encode(source_key))
    key = _sha(encode([source_digest, policy.VERSION, policy.RENDER_VERSION, rdBase.rdkitVersion]))
    return rules_digest, source_digest, key


def _summary(result, result_digest):
    report = result.get("validation") or {}
    verified = result.get("verified_ids")
    return {"version": report.get("version"), "render_version": report.get("render_version"),
            "engine": result.get("engine"), "status": report.get("status"),
            "verified": len(verified) if verified is not None else None,
            "scope_complete": (result.get("draft_scope") or {}).get("complete"),
            "result_digest": result_digest}


@dataclass(frozen=True)
class Assessment:
    key: str
    summary: dict
    result: dict
    reassessment: str | None

    def bind(self, db, revision, job, acknowledged):
        """Called in the same transaction as the single review allowed for a revision."""
        current = self.summary["current"]
        db.execute("""INSERT INTO stage1_review_assessments(
            revision_id, project_id, coverage_job_id, rules_digest, source_digest, assessment_key,
            result_digest, validation_version, render_version, summary, reassessment, acknowledged)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""", (
            revision["id"], revision["project_id"], job["id"], self.summary["rules_digest"],
            self.summary["original"]["result_digest"], self.key, current["result_digest"],
            current["version"], current["render_version"], encode(current), self.reassessment, int(acknowledged),
        ))


class Stage1Assessments:
    """Retain the actual preview across requests, including a time-limited scope search.

    GET never writes. Only review persists a separate result, and only if it differs
    from the original job. An evicted preview can be recalculated, but if its output
    changes the original consent digest will no longer match.
    """
    def __init__(self):
        self._cache = OrderedDict()
        self._lock = Lock()

    def _reassess(self, key, rules, records, original):
        from markush.work import calculate

        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key]
        result = calculate(decode(records), decode(rules), [], lambda _: None, alignment=original.get("alignment"))
        raw = encode(result)
        with self._lock:
            # Concurrent readers of the same snapshot must see the same completed search.
            raw = self._cache.setdefault(key, raw)
            while len(self._cache) > 16 or sum(map(len, self._cache.values())) > 16_000_000:
                self._cache.popitem(last=False)
        return raw

    def assess(self, revision, job, records, *, archived=None, extension=None):
        rules_digest, source_digest, key = assessment_identity(revision, job, records)
        original = decode(job["result"])
        raw = None
        if archived and archived["assessment_key"] == key:
            raw = archived["reassessment"]
        elif extension and extension["assessment_key"] == key:
            raw = extension["result"]
        if raw is None and not policy.current_validation(original):
            raw = self._reassess(key, revision["data"], records, original)
        result = decode(raw) if raw is not None else original
        current_digest = _sha(encode([key, _sha(raw)])) if raw is not None else source_digest
        return Assessment(key, {
            "rules_digest": rules_digest, "reassessed": raw is not None,
            "original": _summary(original, source_digest),
            "current": _summary(result, current_digest),
            "reviewed": decode(archived["summary"]) if archived else None,
        }, result, raw)

    def read(self, db, revision, job, records):
        archived = None
        # A historical database may be opened read-only without a schema upgrade.
        if revision["reviewed_at"] and db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='stage1_review_assessments'").fetchone():
            archived = db.execute("""SELECT assessment_key,summary,reassessment FROM stage1_review_assessments
                                     WHERE project_id=? AND revision_id=?""",
                                  (revision["project_id"], revision["id"])).fetchone()
        extension = None
        if not revision["reviewed_at"] and db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='stage1_scope_progress'").fetchone():
            extension = db.execute("""SELECT assessment_key,result FROM stage1_scope_progress
                                      WHERE revision_id=?""",(revision["id"],)).fetchone()
        return self.assess(revision, job, records, archived=archived, extension=extension)
