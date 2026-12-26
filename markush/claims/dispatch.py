"""Request-local proof for automatic review. Never reselect substitute pages at send time."""

from dataclasses import dataclass, replace
from hashlib import file_digest
from typing import Callable

from markush.projects.access import (
    access,
    evidence_rows,
    live_user,
    missing,
    require_layering_access,
    scoped,
    stable_read,
)
from markush.storage import Store, encode, fingerprint
from .generalization_rules import load_rule_config
from .review_policy import ReviewConflict


def _job(db, project, kind, target):
    row = db.execute(
        """SELECT id,payload,result FROM jobs WHERE project_id=? AND kind=? AND target=?
           AND status='done' ORDER BY created DESC,rowid DESC LIMIT 1""",
        (project, kind, target),
    ).fetchone()
    if not row or not row["result"]:
        raise ReviewConflict("核验或候选依据已失效，请重新生成。")
    return fingerprint(encode(tuple(row)))


def scaffold_snapshot(db, project, head):
    batch = head["batch_id"]
    return fingerprint(encode([batch, head["head_id"], _job(db, project, "scaffolds", batch)]))


def _guidance(db, page, item):
    row = db.execute(
        """SELECT g.*,o.project_id FROM case_guidance g
           JOIN opinions o ON o.id=g.opinion_id AND o.applied_revision=g.revision_id
           JOIN revisions r ON r.id=g.revision_id AND r.project_id=o.project_id
           JOIN projects p ON p.id=o.project_id AND p.deleted_at IS NULL
           WHERE g.id=? AND g.evidence_id=? AND g.withdrawn=0 AND o.status='accepted'
                 AND r.reviewed_at IS NOT NULL""",
        (item["id"], page),
    ).fetchone()
    if not row or any(row[key] != value for key, value in item.items()):
        raise ReviewConflict("共享指导已撤回或更新，请重新准备证据包。")
    return tuple(row)


def _document(db, ref, *, upper):
    doc = db.execute(
        """SELECT d.project_id,d.sha256,d.shared FROM documents d
           JOIN projects p ON p.id=d.project_id AND p.deleted_at IS NULL
           WHERE d.id=? AND d.kind=? AND d.status='ready'""",
        (ref["document_id"], ref["kind"]),
    ).fetchone()
    if not doc or ref["superseded"]:
        missing()
    figure = None
    if upper and ref["kind"] == "case":
        from markush.documents.pdf_quality import PDF_TEXT_VERSION

        parsed = db.execute(
            """SELECT EXISTS(SELECT 1 FROM json_each(result,'$.figure_pages') WHERE value=?) AS figure
               FROM jobs WHERE project_id=? AND kind='pdf' AND target=?
               AND request_key='pdf:'||target AND status='done'
               AND json_extract(result,'$.parser_version')=?""",
            (ref["page"], doc["project_id"], ref["document_id"], PDF_TEXT_VERSION),
        ).fetchone()
        if not parsed:
            raise ReviewConflict("案例解析状态已更新，请重新选择。")
        figure = parsed["figure"]
    return doc, figure


def _image_versions(store, documents):
    # PDFs are immutable. Check replacement and in-place edits across the
    # potentially expensive digest, SQL reads and serialization. Exclude atime.
    versions = []
    for document in documents:
        try:
            stat = store.original(document).stat()
        except OSError:
            raise ReviewConflict("案例原件不可用，请重新确认。") from None
        versions.append((stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns))
    return tuple(versions)


@dataclass(frozen=True)
class Dispatch:
    store: Store
    project: str
    actor: str
    task: str
    revision: str | None
    batch: str
    pages: tuple[str, ...]
    guidance: tuple[tuple[str, dict], ...]
    packet: str | None
    approval: Callable | None
    before_send: Callable | None
    signature: str
    image_sources: tuple[tuple[str, str], ...]
    image_pages: tuple[tuple[str, str, int], ...]
    image_versions: tuple[tuple[int, ...], ...]
    rule_config: dict | None

    @classmethod
    def capture(
        cls,
        db,
        store,
        project,
        user,
        task,
        version,
        batch,
        refs,
        *,
        packet=None,
        approval=None,
        before_send=None,
        image_refs=(),
    ):
        pages = tuple(ref["id"] for ref in refs)
        guidance = (
            tuple((ref["id"], item) for ref in refs for item in ref.get("guidance", [])[:2]) if packet else ()
        )
        images = tuple(dict.fromkeys(ref["document_id"] for ref in image_refs))
        inputs = dict(
            store=store,
            project=project,
            actor=user["id"],
            task=task,
            revision=version["id"] if version else None,
            batch=batch["id"],
            pages=pages,
            guidance=guidance,
            packet=packet,
            approval=approval,
            before_send=before_send,
            image_pages=tuple((r["id"], r["document_id"], r["page"]) for r in image_refs),
            image_versions=_image_versions(store, images),
            rule_config=load_rule_config(store.root) if task == "upper_layering" else None,
        )
        request = cls(**inputs, signature="", image_sources=())
        signature, docs = request._read(db, version, batch, refs)
        request._check_approval(batch, refs, docs)
        sources = tuple((key, docs[key]) for key in images)
        return replace(request, signature=signature, image_sources=sources)

    def _read(self, db, version, batch, refs):
        user = live_user(db, self.actor)
        head = access(db, self.project, user)
        if self.task in ("upper_layering", "layering"):
            require_layering_access(user)
        if (
            head["batch_id"] != self.batch
            or head["head_id"] != self.revision
            or (version and version["batch_id"] != self.batch)
        ):
            raise ReviewConflict("基础稿或批次已更新，请重新生成。")
        upper = self.task == "upper_layering"
        state = [dict(version) if version else None, dict(batch)]
        if upper:
            state.extend(
                (_job(db, self.project, "coverage", self.revision), self.image_pages, self.rule_config)
            )
        if self.task == "scaffold":
            state.append(_job(db, self.project, "scaffolds", self.batch))
        if self.packet:
            state.append(dict(scoped(db, "packets", self.project, self.packet)))
        docs = {}
        for ref in refs:
            doc, figure = _document(db, ref, upper=upper)
            if doc["project_id"] != self.project and not (ref["kind"] == "case" and doc["shared"]):
                missing()
            if self.approval and ref["text_source"] not in {
                "pdf",
                "ocr",
                "llm_ocr",
                "embedded_ocr",
                "page_image",
            }:
                raise ReviewConflict("原件授权不包括补录内容，请选择已获准的解析证据。")
            docs[ref["document_id"]] = doc["sha256"]
            state.append(
                (doc["project_id"], doc["sha256"], figure, {k: v for k, v in ref.items() if k != "guidance"})
            )
        state.extend(_guidance(db, page, item) for page, item in self.guidance)
        return fingerprint(encode(state)), docs

    def _check_approval(self, batch, refs, docs):
        if self.approval:
            approved = self.approval(batch, self.store.root)
            if not approved or any(
                not approved.get(ref["kind"]) or approved[ref["kind"]] != docs[ref["document_id"]]
                for ref in refs
            ):
                raise ReviewConflict("证据与本次获准的资料不符，请重新确认。")

    def validate(self, db):
        if self.before_send and not self.before_send():
            raise ReviewConflict("分层授权已失效，请重新确认。")
        version = scoped(db, "revisions", self.project, self.revision) if self.revision else None
        batch = scoped(db, "batches", self.project, self.batch)
        refs = evidence_rows(db, self.project, self.pages)
        current, docs = self._read(db, version, batch, refs)
        if current != self.signature:
            raise ReviewConflict("基础稿、批次或证据已更新，请重新准备。")

        # Check the published rules and external switches after building the snapshot.
        # The final SQLite fence also detects a concurrent rule publication.
        if self.rule_config is not None and load_rule_config(self.store.root) != self.rule_config:
            raise ReviewConflict("概括规则已更新，请重新生成。")
        if self.before_send and not self.before_send():
            raise ReviewConflict("分层授权已失效，请重新确认。")
        self._check_approval(batch, refs, docs)
        if _image_versions(self.store, dict(self.image_sources)) != self.image_versions:
            raise ReviewConflict("案例原件已变更，请重新确认。")
        if self.task in ("upper_layering", "layering"):
            require_layering_access(live_user(db, self.actor))

    def check(self):
        for document, expected in self.image_sources:
            try:
                with self.store.original(document).open("rb") as source:
                    if file_digest(source, "sha256").hexdigest() != expected:
                        raise ReviewConflict("案例原件已变更，请重新确认。")
            except OSError:
                raise ReviewConflict("案例原件不可用，请重新确认。") from None
        stable_read(self.store, self.validate)
        return True
