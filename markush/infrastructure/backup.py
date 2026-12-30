from contextlib import closing
import hashlib
import re
import shutil
import sqlite3
import tempfile
import zipfile
from pathlib import Path

from markush.claims.generalization_rules import initialize_rule_state, prepare_rule_snapshot
from markush.jobs.consent import revoke_pending


def checksum(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def documents(database):
    with closing(sqlite3.connect(database)) as db:
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("数据库完整性校验失败。")
        rows = db.execute("SELECT id,sha256 FROM documents").fetchall()
    if any(not re.fullmatch(r"[0-9a-f]{32}", identifier) for identifier, _ in rows):
        raise ValueError("数据库中的原件编号无效。")
    return rows


def backup(store, target):
    target = Path(target).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    if not store.database.is_file():
        raise ValueError("数据目录尚未初始化。")
    if target.exists():
        raise ValueError("备份目标文件已存在。")
    with tempfile.TemporaryDirectory(dir=target.parent) as work:
        temp = Path(work)
        snapshot = temp / "lab.sqlite3"
        with store.connection() as source, closing(sqlite3.connect(snapshot)) as destination:
            source.backup(destination)
            with destination:
                destination.execute("BEGIN IMMEDIATE")
                prepare_rule_snapshot(destination, store.root)
        temp_zip = temp / "backup.zip"
        with zipfile.ZipFile(temp_zip, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.write(snapshot, "lab.sqlite3")
            for identifier, expected in documents(snapshot):
                path = store.original(identifier)
                if checksum(path) != expected:
                    raise ValueError(f"原件校验失败 {identifier}")
                archive.write(path, f"originals/{identifier}.pdf")
        temp_zip.rename(target)
    return target


def restore(target, archive_path):
    target = Path(target).resolve()
    if target.exists():
        raise ValueError("请将备份恢复到一个全新的目录。")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temporary:
        temp = Path(temporary) / "restored"
        temp.mkdir()
        (temp / "originals").mkdir()
        with zipfile.ZipFile(archive_path) as archive:
            names = archive.namelist()
            if "lab.sqlite3" not in names:
                raise ValueError("备份包缺少数据库。")
            if len(set(names)) != len(names) or any(
                    name != "lab.sqlite3" and not re.fullmatch(r"originals/[0-9a-f]{32}\.pdf", name) for name in names):
                raise ValueError("备份包包含非法文件。")
            for name in names:
                with archive.open(name) as source, (temp / name).open("xb") as destination:
                    shutil.copyfileobj(source, destination)
        for identifier, expected in documents(temp / "lab.sqlite3"):
            if checksum(temp / "originals" / (identifier + ".pdf")) != expected:
                raise ValueError(f"恢复原件校验失败 {identifier}")
        # Avoid restoring previously authenticated browser sessions.
        with closing(sqlite3.connect(temp / "lab.sqlite3")) as db, db:
            db.execute("BEGIN IMMEDIATE")
            initialize_rule_state(db)
            db.execute("DELETE FROM sessions")
            # Restoring a workspace never reactivates external preview grants,
            # including process-level batch IDs that match the recovered data.
            db.execute("""INSERT INTO audit(project_id,user_id,action,target,created)
                          SELECT id,NULL,'preview.permission','restored-off',unixepoch() FROM projects""")
            revoke_pending(db, "恢复备份后请重新确认模型请求。")
            # This applies to failed jobs too, and to any later attempt to
            # correct the scope of an already saved, unreviewed automatic draft.
            db.execute("""INSERT INTO audit(project_id,user_id,action,target,created)
                          SELECT project_id,NULL,'draft.restored',id,unixepoch() FROM jobs
                          WHERE kind='scaffolds' AND request_key='scaffolds:' || target
                            AND json_valid(payload) AND json_extract(payload,'$.draft_author') IS NOT NULL""")
            db.execute("""UPDATE jobs SET payload=json_remove(payload,'$.synthetic_demo','$.demo_actor')
                          WHERE kind='scaffolds' AND status IN ('running','queued','failed')
                            AND json_valid(payload) AND json_extract(payload,'$.synthetic_demo')""")
            db.execute("UPDATE jobs SET status='queued',progress='备份恢复后重新排队' WHERE status='running'")
        temp.rename(target)
    return target

