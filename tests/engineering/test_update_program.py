"""Run update failure paths with synthetic programs and no system installers."""
import json

import pytest

from scripts import update_program as installer


def build(root, version, *extra):
    manifest = {}
    for name in ["markush/app.py", "frontend/dist/index.html", *extra]:
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(version)
        manifest[name] = installer.digest(target)
    (root / installer.MANIFEST).write_text(json.dumps(manifest))
    return root


def contents(root):
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def programs(tmp_path):
    installed = build(tmp_path / "installed", "old", "markush/original.py", "frontend/dist/assets/v1.js")
    (installed / "my-notes.txt").write_text("user file")
    payload = build(tmp_path / "payload", "new", "markush/nested/feature.py", "frontend/dist/assets/v2.js")
    return payload, installed, tmp_path / "backups"


def test_upgraded_program_has_no_stale_modules_and_can_be_rolled_back(programs):
    payload, installed, backup = programs
    old = contents(installed)
    installer.upgrade(payload, installed, backup)
    assert not (installed / "markush/original.py").exists()
    assert not (installed / "frontend/dist/assets/v1.js").exists()
    assert (installed / "my-notes.txt").read_text() == "user file"
    assert installer.verify(installed) == installer.verify(payload)
    installer.rollback(installed, backup)
    assert contents(installed) == old
    assert (backup / "displaced/markush/nested/feature.py").read_text() == "new"


def test_cannot_roll_back_over_later_local_changes(programs):
    payload, installed, backup = programs
    installer.upgrade(payload, installed, backup)
    (installed / "markush/app.py").write_text("edited")
    before = contents(installed)
    with pytest.raises(ValueError, match="modified"):
        installer.rollback(installed, backup)
    assert contents(installed) == before


def test_failed_copy_restores_overwritten_and_displaced_files(programs, monkeypatch):
    payload, installed, backup = programs
    old = contents(installed)
    copy = installer.copy

    def partial(source, target):
        if source == payload / installer.MANIFEST:
            target.write_text("interrupted manifest")
            raise OSError("injected copy failure")
        copy(source, target)

    monkeypatch.setattr(installer, "copy", partial)
    with pytest.raises(OSError, match="injected"):
        installer.upgrade(payload, installed, backup)
    assert contents(installed) == old
    assert (backup / "displaced" / installer.MANIFEST).read_text() == "interrupted manifest"


def test_unknown_module_in_legacy_directory_requires_new_install(programs):
    payload, installed, backup = programs
    (installed / installer.MANIFEST).unlink()
    old = contents(installed)
    with pytest.raises(ValueError, match="Unknown old"):
        installer.upgrade(payload, installed, backup)
    assert contents(installed) == old
    assert not backup.exists()


def test_legacy_upgrade_and_rollback_keep_user_files(tmp_path):
    installed = build(tmp_path / "legacy", "v1")
    payload = build(tmp_path / "payload", "v2", "markush/nested/example.py")
    (installed / installer.MANIFEST).unlink()
    (installed / "custom.txt").write_text("user record")
    old = contents(installed)
    backup = tmp_path / "backup"
    installer.upgrade(payload, installed, backup)
    assert installer.verify(installed) == installer.verify(payload)
    installer.rollback(installed, backup)
    assert contents(installed) == old


@pytest.mark.parametrize("where", ["payload", "installed", "obsolete", "collision"])
def test_modified_or_missing_files_fail_before_writing(programs, where):
    payload, installed, backup = programs
    if where == "payload":
        (payload / "frontend/dist/index.html").unlink()
    elif where == "installed":
        (installed / "markush/app.py").write_text("edited locally")
    elif where == "collision":
        (installed / "markush/nested").mkdir()
        (installed / "markush/nested/feature.py").write_text("independent user module")
    else:
        (installed / "markush/original.py").write_text("independent edit")
    old = contents(installed)
    with pytest.raises(ValueError):
        installer.upgrade(payload, installed, backup)
    assert contents(installed) == old
    assert not backup.exists()


@pytest.mark.parametrize("before,after", [("markush/foo/__init__.py", "markush/foo.py"),
                                         ("markush/foo.py", "markush/foo/__init__.py")])
def test_same_name_module_and_package_collision_rejected(tmp_path, before, after):
    payload = build(tmp_path / "payload", "new", after)
    installed = build(tmp_path / "installed", "old", before)
    with pytest.raises(ValueError, match="Conflicting Python module"):
        installer.check_upgrade(payload, installed)


@pytest.mark.parametrize("path", ["markush/../oops", "instance/lab.sqlite3", "scripts/../../file", "markush/a:alt"])
def test_manifest_cannot_manage_paths_outside_the_program(tmp_path, path):
    with pytest.raises(ValueError, match="Invalid runtime path"):
        installer.checked(tmp_path, path)


def test_unlisted_module_in_extracted_package_is_rejected(programs):
    payload, installed, backup = programs
    (payload / "markush/stale.py").write_text("pass")
    with pytest.raises(ValueError, match="Unknown old Python module"):
        installer.upgrade(payload, installed, backup)
    assert not backup.exists()



def test_installers_old_guide_copy_becomes_a_managed_link_only_if_unmodified(tmp_path):
    installed = build(tmp_path / "installed", "old", "docs/offline-deployment.md", "docs/stage-03.md")
    legacy = installed / "DEPLOY.md"
    legacy.write_text("old")
    payload = build(tmp_path / "payload", "new", "DEPLOY.md", "docs/offline-deployment.md", "docs/DEPLOYMENT.md")
    backup = tmp_path / "backup"
    before = contents(installed)
    installer.upgrade(payload, installed, backup)
    assert legacy.read_text() == "new"
    assert not (installed / "docs/stage-03.md").exists()
    installer.rollback(installed, backup)
    assert contents(installed) == before
    legacy.write_text("local notes")
    with pytest.raises(ValueError, match="Local file"):
        installer.check_upgrade(payload, installed)
    assert legacy.read_text() == "local notes"


def test_manifest_free_moved_module_requires_matching_bytes(tmp_path, monkeypatch):
    installed = build(tmp_path / "legacy", "old", "markush/example.py")
    payload = build(tmp_path / "payload", "new", "markush/_compat/example.py")
    (installed / installer.MANIFEST).unlink()
    original = installed / "markush/example.py"
    original.write_bytes(b"a\nb\n")
    known = {"markush/example.py": [installer.digest(original)]}
    (tmp_path / "legacy_modules.json").write_text(json.dumps(known))
    monkeypatch.setattr(installer, "__file__", str(tmp_path / "update_program.py"))
    backup = tmp_path / "backup"
    original.write_bytes(b"edited")
    with pytest.raises(ValueError, match="Modified legacy module"):
        installer.upgrade(payload, installed, backup)
    assert not backup.exists()
    assert original.read_bytes() == b"edited"
    original.write_bytes(b"a\r\nb\r\n")
    before = contents(installed)
    installer.upgrade(payload, installed, backup)
    assert not original.exists()
    assert (backup / "retired/markush/example.py").read_bytes() == b"a\r\nb\r\n"
    installer.rollback(installed, backup)
    assert contents(installed) == before
