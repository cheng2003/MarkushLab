import contextlib
import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
import uuid
from pathlib import Path

LOCAL_PREVIEW_USER = "markush-local-preview"

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
    id TEXT PRIMARY KEY, username TEXT NOT NULL UNIQUE, secret TEXT NOT NULL, admin INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions(
    token TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS projects(
    id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL, created INTEGER NOT NULL,
    batch_id TEXT, head_id TEXT, deleted_at INTEGER, created_by TEXT REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS members(
    project_id TEXT NOT NULL REFERENCES projects(id), user_id TEXT NOT NULL REFERENCES users(id),
    role TEXT NOT NULL CHECK(role IN ('editor','reviewer')), PRIMARY KEY(project_id,user_id)
);
CREATE TABLE IF NOT EXISTS batches(
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
    filename TEXT NOT NULL, sha256 TEXT NOT NULL, records TEXT NOT NULL, created INTEGER NOT NULL,
    source_batch_id TEXT REFERENCES batches(id)
);
CREATE TABLE IF NOT EXISTS revisions(
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
    batch_id TEXT NOT NULL REFERENCES batches(id), parent_id TEXT REFERENCES revisions(id),
    stage INTEGER NOT NULL, data TEXT NOT NULL, author TEXT NOT NULL REFERENCES users(id),
    created INTEGER NOT NULL, reviewed_by TEXT REFERENCES users(id), reviewed_at INTEGER
);
CREATE TABLE IF NOT EXISTS documents(
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
    kind TEXT NOT NULL CHECK(kind IN ('case','prior','support')), filename TEXT NOT NULL,
    title TEXT NOT NULL, publication TEXT NOT NULL, published TEXT NOT NULL,
    tags TEXT NOT NULL, sha256 TEXT NOT NULL, created INTEGER NOT NULL, pages INTEGER,
    status TEXT NOT NULL, message TEXT NOT NULL DEFAULT '', shared INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS evidence(
    id TEXT PRIMARY KEY, document_id TEXT NOT NULL REFERENCES documents(id),
    page INTEGER NOT NULL, section TEXT NOT NULL, label TEXT NOT NULL, excerpt TEXT NOT NULL, smiles TEXT,
    text_source TEXT, superseded INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS evidence_document_page ON evidence(document_id,page);
CREATE INDEX IF NOT EXISTS evidence_doc_active ON evidence(document_id,superseded,page);
CREATE INDEX IF NOT EXISTS documents_project_created ON documents(project_id,created DESC);
CREATE INDEX IF NOT EXISTS documents_shared_kind ON documents(shared,kind);
CREATE INDEX IF NOT EXISTS revisions_project_created ON revisions(project_id,created DESC);
CREATE INDEX IF NOT EXISTS members_user_project ON members(user_id,project_id);
CREATE VIRTUAL TABLE IF NOT EXISTS evidence_search USING fts5(evidence_id UNINDEXED, tokens);
CREATE TABLE IF NOT EXISTS jobs(
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
    kind TEXT NOT NULL, status TEXT NOT NULL, target TEXT NOT NULL, request_key TEXT NOT NULL,
    payload TEXT NOT NULL, result TEXT, error TEXT, progress TEXT NOT NULL, created INTEGER NOT NULL, timing TEXT,
    UNIQUE(project_id,request_key)
);
CREATE TABLE IF NOT EXISTS drawing_diagnostics(
    job_id TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
    evidence TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS jobs_pending ON jobs(status,created);
CREATE INDEX IF NOT EXISTS jobs_project_created ON jobs(project_id,created DESC);
CREATE INDEX IF NOT EXISTS jobs_project_kind_target ON jobs(project_id,kind,target);
CREATE TABLE IF NOT EXISTS stage1_review_assessments(
    revision_id TEXT PRIMARY KEY REFERENCES revisions(id),
    project_id TEXT NOT NULL REFERENCES projects(id),
    coverage_job_id TEXT NOT NULL REFERENCES jobs(id),
    rules_digest TEXT NOT NULL, source_digest TEXT NOT NULL,
    assessment_key TEXT NOT NULL, result_digest TEXT NOT NULL,
    validation_version INTEGER NOT NULL, render_version INTEGER NOT NULL,
    summary TEXT NOT NULL, reassessment TEXT,
    acknowledged INTEGER NOT NULL CHECK(acknowledged IN (0,1))
);
CREATE TABLE IF NOT EXISTS packets(
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), task TEXT NOT NULL,
    revision_id TEXT REFERENCES revisions(id), body TEXT NOT NULL, created INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS opinions(
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), packet_id TEXT NOT NULL REFERENCES packets(id),
    revision_id TEXT REFERENCES revisions(id), body TEXT NOT NULL, source TEXT NOT NULL,
    status TEXT NOT NULL, resolution TEXT NOT NULL DEFAULT '', resolved_by TEXT REFERENCES users(id), created INTEGER NOT NULL,
    applied_revision TEXT REFERENCES revisions(id)
);
CREATE INDEX IF NOT EXISTS opinions_project_created ON opinions(project_id,created DESC);
CREATE TABLE IF NOT EXISTS case_guidance(
    id TEXT PRIMARY KEY, evidence_id TEXT NOT NULL REFERENCES evidence(id), opinion_id TEXT NOT NULL REFERENCES opinions(id),
    revision_id TEXT NOT NULL REFERENCES revisions(id), author TEXT NOT NULL REFERENCES users(id),
    text TEXT NOT NULL, created INTEGER NOT NULL, withdrawn INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS guidance_evidence ON case_guidance(evidence_id,withdrawn,created);
CREATE UNIQUE INDEX IF NOT EXISTS guidance_active ON case_guidance(opinion_id) WHERE withdrawn=0;
CREATE TABLE IF NOT EXISTS feedback(
    id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
    text TEXT NOT NULL, page TEXT NOT NULL DEFAULT '', created INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS feedback_created ON feedback(created DESC);
CREATE TABLE IF NOT EXISTS audit(
    id INTEGER PRIMARY KEY, project_id TEXT, user_id TEXT, action TEXT NOT NULL, target TEXT NOT NULL, created INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS stage1_change_receipts(
    preview_id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
    parent_id TEXT NOT NULL REFERENCES revisions(id), actor TEXT NOT NULL REFERENCES users(id),
    endpoint TEXT NOT NULL, source TEXT NOT NULL, choice TEXT NOT NULL,
    rule_digest TEXT NOT NULL, outcome_digest TEXT NOT NULL, confirmed INTEGER NOT NULL,
    response TEXT NOT NULL, created INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS stage1_assignment_decisions(
    revision_id TEXT NOT NULL REFERENCES revisions(id),
    input_id TEXT NOT NULL, line INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('lock','reject_history')),
    source_revision TEXT NOT NULL REFERENCES revisions(id),
    PRIMARY KEY(revision_id,input_id), UNIQUE(revision_id,line)
);
CREATE TABLE IF NOT EXISTS stage1_scope_progress(
    revision_id TEXT PRIMARY KEY REFERENCES revisions(id), assessment_key TEXT NOT NULL,
    generation TEXT NOT NULL, result TEXT NOT NULL, evidence BLOB NOT NULL,
    evidence_digest TEXT NOT NULL, updated INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS stage1_drawing_scratch(
    project_id TEXT NOT NULL REFERENCES projects(id), actor TEXT NOT NULL REFERENCES users(id),
    batch_id TEXT NOT NULL REFERENCES batches(id), parent_id TEXT NOT NULL,
    token TEXT NOT NULL, drawing_digest TEXT NOT NULL, body TEXT NOT NULL, created INTEGER NOT NULL,
    PRIMARY KEY(project_id, actor, batch_id, parent_id)
);
CREATE TABLE IF NOT EXISTS stage1_drawing_history(
    revision_id TEXT PRIMARY KEY REFERENCES revisions(id),
    decisions TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS stage1_structure_locks(
    revision_id TEXT PRIMARY KEY REFERENCES revisions(id),
    locks TEXT NOT NULL
);
"""


def uid():
    return uuid.uuid4().hex


def now():
    return int(time.time())


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def decode(value):
    return json.loads(value) if value is not None else None


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fingerprint(data):
    return digest(data.encode("utf-8"))


def make_secret(password, salt=None):
    salt = salt or secrets.token_hex(16)
    key = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 600_000)
    return f"{salt}:{key.hex()}"


def verify_password(password, saved):
    if not saved or len(password) > 300:
        return False
    return secrets.compare_digest(make_secret(password, saved.split(":", 1)[0]), saved)


def tokens(text):
    terms = []
    for term in re.findall(r"[A-Za-z0-9]+|[\u3400-\u9fff]+", text.lower()):
        if ord(term[0]) >= 0x3400 and len(term) > 1:
            terms.extend(term[i:i+2] for i in range(len(term)-1))
        else:
            terms.append(term)
    return terms


class Store:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.database = self.root / "lab.sqlite3"
        self.blobs = self.root / "originals"
        self.journal = None

    def initialize(self):
        self.blobs.mkdir(parents=True, exist_ok=True)
        version = sqlite3.sqlite_version_info
        patched = version >= (3, 51, 3) or version in {(3, 44, 6), (3, 50, 7)}
        with self.connection() as db:
            self.journal = db.execute("PRAGMA journal_mode=" + ("WAL" if patched else "DELETE")).fetchone()[0]
            db.executescript(SCHEMA)
            if "deleted_at" not in {row["name"] for row in db.execute("PRAGMA table_info(projects)")}:
                db.execute("ALTER TABLE projects ADD COLUMN deleted_at INTEGER")
            if "created_by" not in {row["name"] for row in db.execute("PRAGMA table_info(projects)")}:
                db.execute("ALTER TABLE projects ADD COLUMN created_by TEXT REFERENCES users(id)")
            db.execute("""UPDATE projects SET created_by=(
                            SELECT a.user_id FROM audit a
                            WHERE a.project_id=projects.id AND a.action='project.create'
                            ORDER BY a.id LIMIT 1)
                          WHERE created_by IS NULL""")
            db.commit()
            if 'shared' not in {row['name'] for row in db.execute('PRAGMA table_info(documents)')}:
                db.execute('ALTER TABLE documents ADD COLUMN shared INTEGER NOT NULL DEFAULT 0')
            if 'source_batch_id' not in {row['name'] for row in db.execute('PRAGMA table_info(batches)')}:
                db.execute('ALTER TABLE batches ADD COLUMN source_batch_id TEXT REFERENCES batches(id)')
            if "text_source" not in {row["name"] for row in db.execute("PRAGMA table_info(evidence)")}:
                db.execute("ALTER TABLE evidence ADD COLUMN text_source TEXT")
            if "superseded" not in {row["name"] for row in db.execute("PRAGMA table_info(evidence)")}:
                db.execute("ALTER TABLE evidence ADD COLUMN superseded INTEGER NOT NULL DEFAULT 0")
            if "timing" not in {row["name"] for row in db.execute("PRAGMA table_info(jobs)")}:
                db.execute("ALTER TABLE jobs ADD COLUMN timing TEXT")

    @contextlib.contextmanager
    def connection(self, write=False):
        db = sqlite3.connect(self.database, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=15000")
        db.execute("PRAGMA foreign_keys=ON")
        if self.journal == "wal":
            db.execute("PRAGMA synchronous=NORMAL")
        db.execute("PRAGMA cache_size=-32000")
        db.execute("PRAGMA temp_store=MEMORY")
        try:
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            if write:
                db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def original(self, document):
        return self.blobs / (document + ".pdf")

    def add_user(self, username, password, admin=False):
        if not re.fullmatch(r"[\w.@-]{2,64}", username) or not 6 <= len(password) <= 300:
            raise ValueError("账号 2–64 字符，密码至少 6 字符。")
        with self.connection(write=True) as db:
            identifier = uid()
            db.execute("INSERT INTO users VALUES (?,?,?,?)", (identifier, username, make_secret(password), int(admin)))
            return identifier


def audit(db, project, actor, action, target):
    db.execute("INSERT INTO audit(project_id,user_id,action,target,created) VALUES(?,?,?,?,?)",
               (project, actor, action, target, now()))


def enqueue(db, project, kind, target, payload, key):
    row = db.execute("SELECT id,status FROM jobs WHERE project_id=? AND request_key=?", (project, key)).fetchone()
    if row:
        return row["id"]
    identifier = uid()
    db.execute("""INSERT INTO jobs(id,project_id,kind,status,target,request_key,payload,result,error,progress,created)
                  VALUES(?,?,?,?,?,?,?,NULL,NULL,?,?)""",
               (identifier, project, kind, "queued", target, key, encode(payload), "排队中", now()))
    return identifier


def saved_manuscript(db, project, batch, revision):
    # Inherit only along this exact revision's parent chain. A sibling draft
    # or a project with identical molecules is not an ancestor.
    saved = db.execute("""WITH RECURSIVE chain(id, parent_id, depth) AS (
        SELECT id, parent_id, 0 FROM revisions WHERE id=? AND project_id=? AND batch_id=?
        UNION ALL
        SELECT r.id,r.parent_id,c.depth+1 FROM chain c JOIN revisions r ON r.id=c.parent_id
        WHERE r.project_id=? AND r.batch_id=?
    ) SELECT m.serial,m.edits,m.revision_id FROM chain c JOIN workspace_manuscripts m ON c.id=m.revision_id
        WHERE m.project_id=? AND m.batch_id=? ORDER BY c.depth, m.serial DESC LIMIT 1""",
                       (revision, project, batch, project, batch, project, batch)).fetchone()
    return (saved["serial"], decode(saved["edits"])) if saved else (0, {})


def _prepare_rules(rules):
    if rules["stage"] == 1:
        from markush.formulas.names import naming_issues
        if conflicts := naming_issues(rules):
            raise ValueError(conflicts[0]["reason"])
    if any(group.get("partial_evidence") for group in rules["groups"]):
        from markush.substituents.review.partial_evidence import clear_stale_partial_evidence
        rules = {**rules, "groups": [clear_stale_partial_evidence(group) for group in rules["groups"]]}
    return rules


def _inherit_revision(db, project, identifier, rules, records, action, outcome, *, decision_change,
                      lock_proof, teaching, structure_add, structure_release, disposition_source):
    # Locks and decisions always follow the parent. Restored teaching may come
    # from a different revision of the same batch, including a blank snapshot.
    if rules["stage"] == 1 and (rules["parent_id"] or decision_change or teaching or structure_add or structure_release):
        from markush.revisions.decisions import inherit_decisions
        from markush.substituents.drawing.catalog import inherit_teaching
        from .revisions import structure_locks
        parent = inherit_decisions(db, project, identifier, rules, records, outcome, decision_change, lock_proof,
                                   restoring=action == "revision.restore")
        lesson_source = parent
        if action == "revision.restore" and disposition_source:
            lesson_source = db.execute("""SELECT id,data FROM revisions
                WHERE id=? AND project_id=? AND batch_id=? AND stage=1""",
                                       (disposition_source, project, rules["batch_id"])).fetchone()
            if lesson_source is None:
                raise ValueError("无法核对历史稿的示教来源。")
        inherit_teaching(db, identifier, rules, teaching, parent=lesson_source)
        structure_locks.inherit(db, identifier, parent["id"] if parent else None, rules["groups"],
                                add=structure_add, release=structure_release)


def _coverage_payload(db, project, rules, records, prior, outcome, auto_total, alignment, disposition_source):
    payload = {"records": records, "rules": rules, "prior": prior, "auto_total": auto_total}
    if rules["stage"] == 1:
        # Keep the reason a row was deferred separate from the chemistry verdict.
        # A later calculation must never silently promote a candidate to an assignment.
        from markush.substituents.review.deferred import carry_deferred
        if deferred := carry_deferred(db, project, rules, records, outcome, disposition_source):
            payload["deferred"] = deferred
    if alignment is not None:
        payload["alignment"] = alignment
    return payload


def save_revision(db, project, actor, rules, records, prior, action="revision.save", outcome=None, *,
                  auto_total=False, alignment=None, decision_change=None, lock_proof=None, teaching=None,
                  structure_add=None, structure_release=None, disposition_source=None, recovery=None):
    """One caller-owned transaction for the draft, inherited state, job, head and audit."""
    rules = _prepare_rules(rules)
    identifier = uid()
    db.execute("INSERT INTO revisions VALUES(?,?,?,?,?,?,?,?,NULL,NULL)", (
        identifier, project, rules["batch_id"], rules["parent_id"], rules["stage"], encode(rules), actor, now(),
    ))
    _inherit_revision(db, project, identifier, rules, records, action, outcome, decision_change=decision_change,
                      lock_proof=lock_proof, teaching=teaching, structure_add=structure_add,
                      structure_release=structure_release, disposition_source=disposition_source)
    db.execute("UPDATE projects SET head_id=? WHERE id=?", (identifier, project))
    payload = _coverage_payload(db, project, rules, records, prior, outcome, auto_total, alignment, disposition_source)
    if rules["stage"] == 1:
        from markush.substituents.review.recovery import carry
        state = carry(db, project, identifier, rules, outcome, disposition_source, action, recovery or {})
        if state:
            payload["recovery"] = state
        if recovery and recovery.get("pending"):
            payload.setdefault("deferred", {}).update(recovery["pending"])
    job = enqueue(db, project, "coverage", identifier, payload, "coverage:" + identifier)
    if outcome is not None:
        db.execute("UPDATE jobs SET status='done',progress='已完成',result=? WHERE id=?", (encode(outcome), job))
    audit(db, project, actor, action, identifier)
    return {"revision_id": identifier, "job_id": job}


def reusable_guidance(db, evidence):
    return [dict(row) for row in db.execute(
        """SELECT id,text,created FROM case_guidance WHERE evidence_id=? AND withdrawn=0
           ORDER BY created DESC,rowid DESC LIMIT 8""", (evidence,))]


def add_evidence(db, document, page, section, label, excerpt, smiles=None, *, text_source=None):
    identifier = uid()
    db.execute("""INSERT INTO evidence(id,document_id,page,section,label,excerpt,smiles,text_source)
                  VALUES(?,?,?,?,?,?,?,?)""", (identifier, document, page, section, label, excerpt, smiles, text_source))
    if text_source != "page_image":
        db.execute("INSERT INTO evidence_search(evidence_id,tokens) VALUES(?,?)",
                   (identifier, " ".join(tokens(f"{label} {excerpt} {smiles or ''}"))))
    return identifier


@contextlib.contextmanager
def instance_lock(root):
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".runner.lock").open("a+b") as stream:
        stream.seek(0)
        if os.name == "nt":
            import msvcrt
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise RuntimeError("该数据目录已经由另一个工作台进程使用。") from exc
            try:
                yield
            finally:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield

