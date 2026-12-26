"""Synthetic receipts, damaged archives and disposable rollback targets."""

import json
import subprocess

import pytest

from scripts import delivery, workflow


def test_receipt_binds_logs_artifact_and_commit(tmp_path):
    info = dict(head="a" * 40, base="b" * 40, tree="c" * 40)
    for name in delivery.ARTIFACTS:
        (tmp_path / name).write_bytes(b"synthetic bundle")
    for step in delivery.STEPS:
        (tmp_path / (step + ".log")).write_text("successful")
    receipt = delivery.receipt(tmp_path, info)
    delivery.check(tmp_path, info, receipt)
    with pytest.raises(ValueError):
        delivery.check(tmp_path, dict(info, head="e" * 40), receipt)
    for name in [*delivery.ARTIFACTS, "smoke-new.log"]:
        file = tmp_path / name
        saved = file.read_bytes()
        file.write_bytes(b"altered")
        with pytest.raises(ValueError):
            delivery.check(tmp_path, info, receipt)
        file.write_bytes(saved)
    with pytest.raises(ValueError):
        delivery.check(tmp_path, info, dict(receipt, status="failed"))


def test_rehearsal_restores_exact_files_and_rejects_modified_payload(tmp_path):
    def build(name):
        root = tmp_path / name
        manifest = {}
        for relative in ["markush/app.py", "frontend/dist/index.html"]:
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(name)
            manifest[relative] = workflow.digest(path)
        (root / "runtime-files.json").write_text(json.dumps(manifest))
        return root

    old = build("old")
    new = build("new")
    before = delivery.inventory(old)
    delivery.exercise(old, new, tmp_path / "backup", lambda *args: None)
    assert delivery.inventory(old) == before
    (new / "markush/app.py").write_text("broken")
    with pytest.raises(ValueError):
        delivery.exercise(old, new, tmp_path / "second", lambda *args: None)
    assert delivery.inventory(old) == before


def test_snapshot_does_not_export_its_own_archive(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        subprocess.run(["git", *args], cwd=repo, check=True)

    git("init", "-b", "main")
    git("config", "user.name", "Synthetic")
    git("config", "user.email", "synthetic@example.invalid")
    git("config", "core.hooksPath", "unused")
    (repo / "source.zip").write_text("fixture")
    git("add", ".")
    git("commit", "-m", "fixture")
    monkeypatch.setattr(workflow, "ROOT", repo)
    monkeypatch.setenv("TEMP", str(repo))
    with workflow.snapshot("HEAD", frontend=False, parent=tmp_path) as export:
        assert not export.is_relative_to(repo)
        assert (export / "source.zip").read_text() == "fixture"
