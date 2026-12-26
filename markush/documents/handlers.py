import hashlib
import os
import shutil
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse

from markush import contracts as c
from . import pdf_vision
from markush.chemistry import identity, molecule
from .pdf_quality import PDF_TEXT_VERSION
from markush.projects.access import access, action_access, evidence_rows, missing, require_management, scoped, stable_read
from markush.storage import add_evidence, audit, decode, encode, enqueue, now, reusable_guidance, tokens, uid

MAX_PDF = 250 * 1024 * 1024


def _intact(path, expected):
    try:
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest() == expected
    except OSError:
        return False


def _reuse_verified(source, uploaded, expected):
    # Keep the new upload until the actual link has passed the check. If the
    # filesystem lacks hard links, reuse the index with the client's own PDF.
    link = uploaded.with_suffix(".link")
    try:
        os.link(source, link)
    except OSError:
        return _intact(source, expected)
    try:
        if not _intact(link, expected):
            return False
        os.replace(link, uploaded)
        return True
    finally:
        link.unlink(missing_ok=True)


class _VerifiedPDF(FileResponse):
    """Serve byte ranges from the checked snapshot, including after a path swap."""

    def __init__(self, folder, path, row):
        self.folder = folder
        super().__init__(path, media_type="application/pdf", filename=row["filename"],
                         content_disposition_type="inline", headers={"ETag": f'"{row["sha256"]}"'})

    async def __call__(self, scope, receive, send):
        try:
            # Do not delegate opening a temporary file to the server after cleanup.
            extensions = dict(scope.get("extensions", {}))
            extensions.pop("http.response.pathsend", None)
            await super().__call__({**scope, "extensions": extensions}, receive, send)
        finally:
            self.folder.cleanup()


def read_document(db, project, identifier):
    row = db.execute("""SELECT d.* FROM documents d JOIN projects p ON p.id=d.project_id AND p.deleted_at IS NULL
                        WHERE d.id=? AND (d.project_id=? OR (d.kind='case' AND d.shared=1))""",
                     (identifier, project)).fetchone()
    if not row:
        missing()
    return row


def install_materials(api, store, worker, current):
    @api.post("/api/projects/{project}/documents", status_code=202)
    def upload_document(project: str, file: UploadFile = File(...), kind: str = Form(...), title: str = Form(...),
                        publication: str = Form(""), published: str = Form(""), tags: str = Form(""),
                        allow_external: bool = Form(False), user=Depends(current)):
        with store.connection() as db:
            access(db, project, user)
        if kind not in {"case", "support", "prior"} or not title.strip() or len(title) > 160 or any(
                len(value) > 200 for value in (publication, published, tags)):
            raise HTTPException(400, "材料类别、标题或元数据不合法。")
        if published:
            date.fromisoformat(published)
        if not file.file.read(5) == b"%PDF-":
            raise HTTPException(400, "请上传 PDF。")
        file.file.seek(0)
        identifier = uid()
        path = store.original(identifier)
        checksum = hashlib.sha256()
        length = 0
        try:
            with path.open("xb") as output:
                while chunk := file.file.read(1024 * 1024):
                    length += len(chunk)
                    if length > MAX_PDF:
                        raise HTTPException(413, "PDF 超过 250 MB。")
                    output.write(chunk)
                    checksum.update(chunk)
            with store.connection(write=True) as db:
                access(db, project, user)
                existing = db.execute(
                    "SELECT id FROM documents WHERE project_id=? AND sha256=? AND kind=? AND status<>'failed'",
                    (project, checksum.hexdigest(), kind)).fetchall()
                duplicate = next((item for item in existing
                                  if _intact(store.original(item["id"]), checksum.hexdigest())), None)
                if duplicate:
                    path.unlink(missing_ok=True)
                    return {"document_id": duplicate["id"], "duplicate": True}
                source = db.execute("""SELECT d.id,d.pages,d.message,d.shared,p.result,o.result AS ocr_result
                                       FROM documents d JOIN jobs p ON p.project_id=d.project_id
                                         AND p.request_key='pdf:'||d.id AND p.status='done'
                                       JOIN projects source ON source.id=d.project_id AND source.deleted_at IS NULL
                                       LEFT JOIN jobs o ON o.project_id=d.project_id
                                         AND o.request_key='pdf-ocr:'||d.id
                                       WHERE d.sha256=? AND d.status='ready' AND d.pages IS NOT NULL
                                         AND json_extract(p.result,'$.parser_version')=?
                                         AND (o.id IS NULL OR o.status='done')
                                       ORDER BY (d.project_id=?) DESC,d.created,d.rowid LIMIT 1""",
                                    (checksum.hexdigest(), PDF_TEXT_VERSION, project)).fetchone()
                if source and _reuse_verified(store.original(source["id"]), path, checksum.hexdigest()):
                    db.execute("""INSERT INTO documents(id,project_id,kind,filename,title,publication,published,tags,sha256,created,pages,status,message)
                                  VALUES(?,?,?,?,?,?,?,?,?,?,?,'ready',?)""",
                               (identifier, project, kind, (file.filename or "source.pdf")[:160], title.strip(),
                                publication, published, tags, checksum.hexdigest(), now(), source["pages"],
                                source["message"]))
                    condition = "" if source["shared"] else " AND text_source IN ('pdf','ocr','llm_ocr','embedded_ocr','page_image')"
                    for row in db.execute(f"""SELECT page,section,label,excerpt,smiles,text_source FROM evidence
                                              WHERE document_id=? AND superseded=0{condition}
                                              ORDER BY page,rowid""", (source["id"],)).fetchall():
                        add_evidence(db, identifier, row["page"], row["section"], row["label"], row["excerpt"],
                                     row["smiles"], text_source=row["text_source"])
                    parse_job = enqueue(db, project, "pdf", identifier, {}, "pdf:" + identifier)
                    db.execute("UPDATE jobs SET status='done',result=?,progress='已完成' WHERE id=?",
                               (source["result"], parse_job))
                    if source["ocr_result"]:
                        ocr_job = enqueue(db, project, "pdf_ocr", identifier, {}, "pdf-ocr:" + identifier)
                        db.execute("UPDATE jobs SET status='done',result=?,progress='已完成' WHERE id=?",
                                   (source["ocr_result"], ocr_job))
                    audit(db, project, user["id"], "document.reuse", identifier)
                    return {"document_id": identifier, "reused": True}
                db.execute("""INSERT INTO documents(id,project_id,kind,filename,title,publication,published,tags,sha256,created,pages,status)
                              VALUES(?,?,?,?,?,?,?,?,?,?,NULL,'queued')""",
                           (identifier, project, kind, (file.filename or "source.pdf")[:160], title.strip(),
                            publication, published, tags, checksum.hexdigest(), now()))
                job = enqueue(db, project, "pdf", identifier, {"allow_external": True, "actor": user["id"]} if allow_external else {}, "pdf:" + identifier)
                audit(db, project, user["id"], "document.import", identifier)
                if allow_external:
                    audit(db, project, user["id"], "document.authorize_vision", identifier)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        worker.wake.set()
        return {"document_id": identifier, "job_id": job}

    @api.post("/api/projects/{project}/documents/{document}/ocr", status_code=202)
    def queue_ocr(project: str, document: str, user=Depends(current)):
        with store.connection(write=True) as db:
            access(db, project, user)
            material = scoped(db, "documents", project, document)
            parsed = db.execute(
                "SELECT result FROM jobs WHERE project_id=? AND request_key=? AND status='done'",
                (project, "pdf:" + document),
            ).fetchone()
            pages = decode(parsed["result"]) if parsed else {}
            if material["status"] != "ready" or not (pages.get("pages_without_text") or pages.get("embedded_ocr_pages")):
                raise HTTPException(409, "该材料没有待识别的页面。")
            job = enqueue(db, project, "pdf_ocr", document, {}, "pdf-ocr:" + document)
            db.execute("""UPDATE jobs SET status='queued',payload='{}',error=NULL,progress='排队中'
                          WHERE id=? AND status IN ('done','failed')""", (job,))
            audit(db, project, user["id"], "document.ocr", document)
        worker.ocr_wake.set()
        return {"job_id": job}

    @api.post("/api/projects/{project}/documents/{document}/ai-read", status_code=202)
    def queue_ai_read(project: str, document: str, body: c.AiReadIn | None = None, user=Depends(current)):
        if not body or not body.allow_external:
            raise HTTPException(403, "原页图像将发送给外部模型，请先明确授权本次精读。")
        if not pdf_vision.enabled():
            raise HTTPException(409, "WorkBuddy 视觉模型尚未配置，无法执行 AI 原页精读。")
        with store.connection(write=True) as db:
            access(db, project, user)
            material = scoped(db, "documents", project, document)
            parsed = db.execute(
                "SELECT result FROM jobs WHERE project_id=? AND request_key=? AND status='done'",
                (project, "pdf:" + document),
            ).fetchone()
            if material["status"] != "ready" or not parsed:
                raise HTTPException(409, "请先等待 PDF 解析完成。")
            payload = {"pages": body.pages, "allow_external": True, "actor": user["id"]}
            key = "pdf-ai-ocr:" + document
            previous = db.execute("SELECT id,status,payload FROM jobs WHERE project_id=? AND request_key=?",
                                  (project, key)).fetchone()
            if previous and previous["status"] in ("queued", "running"):
                if decode(previous["payload"]) != payload:
                    raise HTTPException(409, "该材料正在精读其他请求。本次未排队，请等当前任务结束后重试。")
                return {"job_id": previous["id"]}
            job = enqueue(db, project, "pdf_ai_ocr", document, payload, key)
            db.execute("""UPDATE jobs SET status='queued',payload=?,result=NULL,error=NULL,timing=NULL,
                          progress='AI 精读排队中' WHERE id=? AND status IN ('done','failed','cancelled')""",
                       (encode(payload), job))
            audit(db, project, user["id"], "document.ai_read", document)
        worker.ocr_wake.set()
        return {"job_id": job}

    @api.get("/api/projects/{project}/documents/{document}/original")
    def original(project: str, document: str, user=Depends(current)):
        def read(db):
            access(db, project, user)
            return read_document(db, project, document)

        row = stable_read(store, read)
        path = store.original(document)
        if not path.is_file():
            missing()
        folder = TemporaryDirectory(prefix="markush-original-")
        try:
            snapshot = Path(folder.name) / "source.pdf"
            try:
                shutil.copyfile(path, snapshot)
            except OSError:
                missing()
            if not _intact(snapshot, row["sha256"]):
                raise HTTPException(409, "PDF 原件与上传记录不符，请核对材料。")
            current_row = stable_read(store, read)
            if current_row["sha256"] != row["sha256"]:
                raise HTTPException(409, "PDF 原件已变更，请重新打开。")
            return _VerifiedPDF(folder, snapshot, current_row)
        except BaseException:
            folder.cleanup()
            raise

    @api.get("/api/projects/{project}/documents/{document}/evidence")
    def document_evidence(project: str, document: str, user=Depends(current)):
        def read(db):
            access(db, project, user)
            material = read_document(db, project, document)
            rows = [dict(row) for row in db.execute(
                "SELECT * FROM evidence WHERE document_id=? AND superseded=0 ORDER BY page,rowid", (document,))]
            if material["kind"] == "case":
                for item in rows:
                    item["guidance"] = reusable_guidance(db, item["id"])
            return rows

        return stable_read(store, read)

    @api.put("/api/projects/{project}/documents/{document}/share")
    def share(project: str, document: str, shared: bool, user=Depends(current)):
        with store.connection(write=True) as db:
            action_access(db, project, user, "manage")
            row = scoped(db, "documents", project, document)
            if row['kind'] != 'case' or row['status'] != 'ready':
                raise HTTPException(400, '仅已解析的参考案例可发布到部门案例库。')
            db.execute('UPDATE documents SET shared=? WHERE id=?', (int(shared), document))
            audit(db, project, user['id'], 'case.share' if shared else 'case.withdraw', document)
        return {'shared': shared}

    @api.post("/api/projects/{project}/documents/{document}/evidence", status_code=201)
    def new_evidence(project: str, document: str, body: c.EvidenceIn, user=Depends(current)):
        with store.connection(write=True) as db:
            head = access(db, project, user)
            row = scoped(db, "documents", project, document)
            # A new excerpt on an already shared case is immediately public
            # to other projects, even when no structure is attached.
            if row["shared"]:
                require_management(head)
            if row["status"] != "ready" or body.page > row["pages"]:
                raise HTTPException(400, "请在 PDF 解析后填写有效原件页码。")
            mol = molecule(body.smiles) if body.smiles else None
            if body.smiles and (not mol or any(atom.GetAtomicNum() == 0 for atom in mol.GetAtoms())):
                raise HTTPException(400, "请填写可确认为具体结构的 SMILES。")
            identifier = add_evidence(db, document, body.page, body.section, body.label, body.excerpt,
                                      identity(mol) if mol else None, text_source="manual")
            audit(db, project, user["id"], "evidence.add", identifier)
        return {"id": identifier}

    @api.get("/api/projects/{project}/evidence")
    def search_evidence(project: str, q: str = "", kind: str = "", tag: str = "", user=Depends(current)):
        if len(q) > 200 or len(tag) > 100:
            raise HTTPException(400, "检索条件过长。")
        terms = list(dict.fromkeys(tokens(q)))[:24]

        def read(db):
            access(db, project, user)
            base = """SELECT e.*,d.kind,d.title,d.publication,d.published,d.tags
                      FROM evidence e JOIN documents d ON d.id=e.document_id
                      JOIN projects p ON p.id=d.project_id AND p.deleted_at IS NULL """
            conditions = """ WHERE (d.project_id=? OR (d.kind='case' AND d.shared=1)) AND d.status='ready' AND (?='' OR d.kind=?)
                             AND e.superseded=0 AND (?='' OR instr(lower(d.tags),lower(?))>0) """
            args = [project, kind, kind, tag, tag]
            if terms:
                base += " JOIN evidence_search ON evidence_search.evidence_id=e.id "
                conditions += " AND evidence_search MATCH ? ORDER BY bm25(evidence_search),e.page,e.id "
                args.append(" OR ".join('"' + term + '"' for term in terms))
            else:
                conditions += " ORDER BY d.created DESC,e.page,e.id "
            rows = [dict(row) for row in db.execute(base + conditions + " LIMIT 80", args)]
            for item in rows:
                if item["kind"] == "case":
                    item["guidance"] = reusable_guidance(db, item["id"])
            return rows

        return stable_read(store, read)

    @api.get("/api/projects/{project}/evidence/{identifier}")
    def evidence_detail(project: str, identifier: str, user=Depends(current)):
        def read(db):
            access(db, project, user)
            return evidence_rows(db, project, [identifier])[0]

        return stable_read(store, read)

