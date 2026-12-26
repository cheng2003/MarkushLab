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


def test_release_inputs_are_local_and_allowlisted(tmp_path, monkeypatch):
    assets = tmp_path / "assets"
    root = tmp_path / "export"
    modules = tmp_path / "node_modules"
    (modules / "ketcher-react").mkdir(parents=True)
    (modules / "ketcher-react/index.js").write_text("fixture")
    (assets / "xlsx-wheels").mkdir(parents=True)
    (assets / "ocr-runtime/tessdata").mkdir(parents=True)
    (assets / "ocr-runtime/tessdata/lang").write_text("ocr")
    (assets / "ocr-runtime/fixture.dll").write_text("fixture")
    (assets / "ocr-runtime/ignore.txt").write_text("private fixture")
    monkeypatch.setattr(delivery.package_update, "OCR_REQUIRED", ("tessdata/lang",))
    delivery.stage_inputs(root, assets, modules)
    copied = root / "frontend/node_modules/ketcher-react/index.js"
    assert copied.resolve().is_relative_to(root)
    assert not copied.samefile(modules / "ketcher-react/index.js")
    assert (root / "dist/ocr-runtime/tessdata/lang").is_file()
    assert (root / "dist/ocr-runtime/fixture.dll").is_file()
    assert not (root / "dist/ocr-runtime/ignore.txt").exists()


@pytest.mark.parametrize("nested", ["ocr-runtime/tessdata", "xlsx-wheels"])
def test_no_external_directory_links_in_assets(tmp_path, monkeypatch, nested):
    import os

    assets = tmp_path / "assets"
    target = tmp_path / "outside"
    target.mkdir()
    (target / "lang").write_text("synthetic")
    modules = tmp_path / "node_modules"
    modules.mkdir()
    (assets / "ocr-runtime").mkdir(parents=True)
    link = assets / nested
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)
    monkeypatch.setattr(delivery.package_update, "OCR_REQUIRED", ("tessdata/lang",))
    with pytest.raises(ValueError, match="link"):
        delivery.stage_inputs(tmp_path / "export", assets, modules)


def test_rehearsal_requires_real_rollback_and_step_metadata():
    steps = [
        dict(name=name, log=name + ".log", status="passed", exit=0, sha256="a" * 64, command=["cmd"])
        for name in delivery.STEPS
    ]
    result = dict(
        steps=steps,
        transition=dict(before=2, after=3, restored=3, original="b" * 64, rollback="b" * 64),
        receipt=dict(hashes={r["log"]: r["sha256"] for r in steps}),
    )
    delivery.validate(result)
    for fields in [
        dict(original=None, rollback=None),
        dict(original="", rollback=""),
        dict(before=False),
        dict(after=-1),
        dict(restored=2),
        dict(rollback="c" * 64),
    ]:
        with pytest.raises(ValueError):
            delivery.validate(dict(result, transition=dict(result["transition"], **fields)))
    for fields in [dict(exit=False), dict(log="other.log"), dict(status="skipped"), dict(command=[])]:
        with pytest.raises(ValueError):
            delivery.validate(dict(result, steps=[dict(steps[0], **fields), *steps[1:]]))
