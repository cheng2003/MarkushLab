"""Exercise both packagers without a production build, installer or credentials."""
from zipfile import ZipFile

import pytest

from scripts import package_offline, package_update


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    root = tmp_path / "program"

    def file(name, text="synthetic"):
        path = root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(text, encoding="utf8")
        return path

    for module in ("__init__", "__main__", "job_consent", "app"):
        file(f"markush/{module}.py")
    for module in ("__init__", "drawing", "edits", "formulas", "linked", "previews", "selection"):
        file(f"markush/stage1_api/{module}.py")
    file("markush/assets/generalization_rules.json", "{}")
    for name in package_update.SDK_FILES:
        file("integrations/codebuddy-stage1/" + name)
    file("integrations/workbuddy/markush-review/SKILL.md")
    for name in (*package_update.ROOT_FILES, "UPDATE.md"):
        file(name)
    for name in (*package_update.RUNTIME_SCRIPTS, "update-existing.ps1"):
        file("scripts/" + name)
    file("docs/offline-deployment.md")
    file("requirements.txt", "fastapi==1")
    file("requirements-xlsx.txt", "openpyxl==1")
    file("wheels/openpyxl-1-test.whl")
    for chunk in ("DesignWorkspace", "ProjectTools", "Editor", "CanvasSelection", "index"):
        file(f"frontend/dist/assets/{chunk}-new.js")
    file("frontend/dist/index.html", '<script src="/assets/index-new.js"></script>')
    file("frontend/src/molecules-template.xlsx")
    file("instance/lab.sqlite3")
    file("frontend/.env")
    for module in (package_offline, package_update):
        monkeypatch.setattr(module, "ROOT", root)
    monkeypatch.setattr(package_update, "ocr_runtime_files", lambda: [])
    with ZipFile(tmp_path / "seed.zip", "w") as seed:
        for name in ("python-3.12.10-amd64.exe", "wheels/fastapi-1-test.whl", "app/frontend/.env",
                     "app/frontend/dist/assets/old.js", "app/markush/old.py"):
            seed.writestr(name, b"fixture-only")
    return root


def test_package_modes_include_same_stage1_files(tmp_path, runtime):
    package_update.build(tmp_path / "update.zip", runtime / "wheels")
    package_offline.build(tmp_path / "seed.zip", tmp_path / "setup.zip", runtime / "wheels")
    with ZipFile(tmp_path / "update.zip") as update, ZipFile(tmp_path / "setup.zip") as setup:
        common = {name for name in update.namelist() if name.startswith("app/")}
        assert "app/markush/stage1_api/formulas.py" in common
        assert "app/markush/assets/generalization_rules.json" in common
        assert "app/frontend/src/molecules-template.xlsx" in setup.namelist()
        assert all(update.read(name) == setup.read(name) for name in common)
        for archive in (update, setup):
            assert not any(n.endswith(("old.js", "old.py", ".env", ".sqlite3")) for n in archive.namelist())


@pytest.mark.parametrize("missing", ["markush/stage1_api/drawing.py", "markush/assets/generalization_rules.json",
                                     "frontend/dist/assets/Editor-new.js", "frontend/dist/assets/index-new.js",
                                     "integrations/codebuddy-stage1/chain-session.mjs"])
def test_incomplete_stage1_bundle_fails_before_creating_archive(tmp_path, runtime, missing):
    (runtime / missing).unlink()
    target = tmp_path / "incomplete.zip"
    with pytest.raises(ValueError, match="Missing"):
        package_update.build(target, runtime / "wheels")
    with pytest.raises(ValueError, match="Missing"):
        package_offline.build(tmp_path / "seed.zip", target, runtime / "wheels")
    assert not target.exists()
