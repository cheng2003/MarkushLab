"""Synthetic receipts, damaged archives and disposable rollback targets."""

import json
import subprocess

import pytest

from scripts import delivery, workflow


def test_receipt_binds_logs_artifact_and_commit(tmp_path):
    info = dict(head="a" * 40, base="b" * 40, tree="c" * 40)
    for name in delivery.ARTIFACTS:
        (tmp_path / name).write_bytes(b"synthetic bundle")
    for archive in tmp_path.glob("*.zip"):
        digest = delivery.update_program.digest(archive)
        archive.with_suffix(".sha256").write_text(digest + "  " + archive.name)
    for step in delivery.STEPS:
        (tmp_path / (step + ".log")).write_text("successful")
    for name in ("recovery-cases.log", "recovery.xml", "program-inventories.json"):
        (tmp_path / name).write_text("fixture")
    receipt = delivery.receipt(tmp_path, info)
    delivery.check(tmp_path, info, receipt)
    with pytest.raises(ValueError):
        delivery.check(tmp_path, dict(info, head="e" * 40), receipt)
    for name in [*delivery.ARTIFACTS, "smoke-new.log", "recovery-cases.log", "recovery.xml", "program-inventories.json"]:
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

    def invoke(action, installed, backup):
        if action == "upgrade":
            delivery.update_program.upgrade(new, installed, backup)
        elif action == "rollback":
            delivery.update_program.rollback(installed, backup)

    delivery.exercise(old, new, tmp_path / "backup", lambda *args: None, invoke)
    assert delivery.inventory(old) == before
    (new / "markush/app.py").write_text("broken")
    with pytest.raises(ValueError):
        delivery.exercise(old, new, tmp_path / "second", lambda *args: None, invoke)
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
    transition = dict(before=2, after=3, restored=3, original="b" * 64, rollback="b" * 64)
    delivery.validate_transition(transition)
    for fields in [
        dict(original=None, rollback=None),
        dict(original="", rollback=""),
        dict(before=False),
        dict(after=-1),
        dict(restored=2),
        dict(rollback="c" * 64),
    ]:
        with pytest.raises(ValueError):
            delivery.validate_transition(dict(transition, **fields))


@pytest.fixture
def update_bundle(tmp_path):
    from zipfile import ZipFile

    source = tmp_path / "source"
    payload = source / "app"
    runtime = {
        "markush/app.py": "# new\n",
        "markush/_compat/example.py": "# moved\n",
        "markush/case_retrieval.py": "# synthetic\n",
        "frontend/dist/index.html": "<p>new</p>",
        "requirements-xlsx.txt": "openpyxl==1\n",
        "dist/ocr-runtime/tesseract.exe": "placeholder, never executed",
        "dist/ocr-runtime/tessdata/eng.traineddata": "fixture",
        "dist/ocr-runtime/tessdata/chi_sim.traineddata": "fixture",
        "dist/ocr-runtime/tessdata/configs/tsv": "fixture",
    }
    managed = {}
    for name, data in runtime.items():
        file = payload / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data.encode())
        managed[name] = workflow.digest(file)
    (payload / "runtime-files.json").write_text(json.dumps(managed), encoding="utf8")
    legacy = tmp_path / "legacy"
    (legacy / "markush").mkdir(parents=True)
    (legacy / "markush/app.py").write_bytes(b"# old\n")
    original = legacy / "markush/example.py"
    original.write_bytes(b"# old implementation\n")
    (legacy / "local-note.txt").write_bytes(b"fixture")
    (source / "legacy_modules.json").write_text(
        json.dumps({"markush/example.py": [workflow.digest(original)]}), encoding="utf8"
    )
    for name, origin in {
        "update.ps1": "scripts/update-existing.ps1",
        "update_program.py": "scripts/update_program.py",
    }.items():
        (source / name).write_bytes((workflow.ROOT / origin).read_bytes())
    (source / "wheels").mkdir()
    (source / "wheels/openpyxl-1-test.whl").write_bytes(b"fixture, never installed")

    def archive(*, omit=None, no_op=False):
        packed = tmp_path / "candidate.zip"
        with ZipFile(packed, "x") as output:
            for file in source.rglob("*"):
                name = file.relative_to(source).as_posix()
                if not file.is_file() or name == omit:
                    continue
                if no_op and name == "update_program.py":
                    updater = file.read_text(encoding="utf8")
                    updater = updater.replace(
                        "        actions[args.action](*args.paths)",
                        '        if args.action not in ("upgrade", "rollback"):\n'
                        "            actions[args.action](*args.paths)",
                    )
                    output.writestr(name, updater)
                else:
                    output.write(file, name)
        bundle = tmp_path / "bundle"
        delivery.extract_archive(packed, bundle)
        return bundle

    return legacy, archive


@pytest.mark.parametrize("manifest", (False, True))
def test_extracted_powershell_and_python_update_and_restore(update_bundle, tmp_path, manifest):
    old, archive = update_bundle
    if manifest:
        files = {
            name: workflow.digest(old / name) for name in ("markush/app.py", "markush/example.py")
        }
        (old / "frontend/dist").mkdir(parents=True)
        (old / "frontend/dist/index.html").write_bytes(b"old page")
        files["frontend/dist/index.html"] = workflow.digest(old / "frontend/dist/index.html")
        (old / "runtime-files.json").write_text(json.dumps(files), encoding="utf8")
    bundle = archive()
    before = delivery.inventory(old)

    def invoke(action, installed, backup):
        command = delivery.bundle_command(action, bundle, installed, backup)
        result = workflow.execute(action, command, tmp_path, tmp_path)
        body = workflow.passed_log(tmp_path, result, command)
        if action == "preflight":
            delivery.check_bundle_log(body, delivery.update_program.check_bundle(bundle))
            assert delivery.inventory(old) == before
            assert not backup.exists()

    def smoke(action, installed):
        if action == "smoke-new":
            assert not (installed / "markush/example.py").exists()
            assert (installed / "markush/_compat/example.py").read_bytes() == b"# moved\n"

    delivery.exercise(old, bundle / "app", tmp_path / "backup", smoke, invoke)
    assert delivery.inventory(old) == before


@pytest.mark.parametrize("part", ("update.ps1", "update_program.py", "legacy_modules.json", "wheels/openpyxl-1-test.whl"))
def test_defective_bundle_is_rejected_before_writing(update_bundle, tmp_path, part):
    old, archive = update_bundle
    bundle = archive(omit=part)
    before = delivery.inventory(old)
    with pytest.raises(ValueError):
        delivery.update_program.check_bundle(bundle)
    backup = tmp_path / "backup"
    command = delivery.bundle_command("preflight", bundle, old, backup)
    step = workflow.execute("preflight", command, tmp_path, tmp_path)
    assert step["status"] == "failed"
    assert delivery.inventory(old) == before
    assert not backup.exists()


def test_zero_exit_without_updating_does_not_pass_exercise(update_bundle, tmp_path):
    old, archive = update_bundle
    bundle = archive(no_op=True)
    before = delivery.inventory(old)

    def invoke(action, installed, backup):
        command = delivery.bundle_command(action, bundle, installed, backup)
        report = workflow.execute(action, command, tmp_path, tmp_path)
        assert report["status"] == "passed"

    with pytest.raises(ValueError, match="Wrong upgraded content"):
        delivery.exercise(old, bundle / "app", tmp_path / "backup", lambda *_: None, invoke)
    assert delivery.inventory(old) == before


@pytest.mark.parametrize("label", ["transition", "legacy_transition"])
def test_rehearsal_rejects_rewritten_rollback_summary(label):
    original = {"local-note.txt": "a" * 64, "markush/app.py": "b" * 64}
    candidate = {"markush/app.py": "c" * 64}
    proof = dict(original=original, upgraded={**original, **candidate}, restored=original)
    inventories = dict(current=proof, legacy=proof)
    summary = delivery.summarize_inventory(proof, candidate)
    result = dict(transition=dict(summary), legacy_transition=dict(summary))
    delivery.validate_inventories(result, inventories, candidate)
    result[label].update(original="0" * 64, rollback="0" * 64)
    with pytest.raises(ValueError, match="Changed rollback summary"):
        delivery.validate_inventories(result, inventories, candidate)


@pytest.mark.parametrize("label", ["transition", "legacy_transition"])
def test_recomputed_inventory_rejects_plausible_count(label):
    before = {"local-note.txt": "a" * 64, "app.py": "b" * 64}
    candidate = {"app.py": "c" * 64}
    proof = dict(original=before, upgraded={**before, **candidate}, restored=before)
    summary = delivery.summarize_inventory(proof, candidate)
    result = dict(transition=dict(summary), legacy_transition=dict(summary))
    result[label]["after"] = 999
    with pytest.raises(ValueError, match="Changed rollback summary"):
        delivery.validate_inventories(result, dict(current=proof, legacy=proof), candidate)


@pytest.mark.parametrize("name", ["baseline", "candidate"])
def test_sidecar_must_match_before_first_receipt(tmp_path, name):
    info = dict(head="a" * 40, base="b" * 40, tree="c" * 40)
    for step in delivery.STEPS:
        (tmp_path / (step + ".log")).write_text("successful")
    for part in ("recovery-cases.log", "recovery.xml", "program-inventories.json"):
        (tmp_path / part).write_text("fixture")
    for label in ("baseline", "candidate"):
        archive = tmp_path / (label + ".zip")
        archive.write_bytes(label.encode())
        digest = delivery.update_program.digest(archive)
        archive.with_suffix(".sha256").write_text(digest + "  " + archive.name)
        assert delivery.archive_digest(archive) == digest
    sidecar = tmp_path / (name + ".sha256")
    sidecar.write_text("0" * 64 + "  " + name + ".zip")
    with pytest.raises(ValueError, match="digest mismatch"):
        delivery.receipt(tmp_path, info)
