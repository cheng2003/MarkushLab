"""Exercise both packagers without a production build, installer or credentials."""
import hashlib
import json
import os
import posixpath
import re
import subprocess
from zipfile import ZipFile

import pytest

from scripts import package_offline, package_update
from scripts.package_frontend import ENTRY_SOURCES, TEMPLATE
from scripts.package_sources import offline_sources, package_sources


def test_missing_development_inventory_cannot_produce_a_partial_installer(tmp_path):
    with pytest.raises(ValueError, match="Git checkout"):
        offline_sources(tmp_path)


def frontend_fixture(file):
    def hashed(name):
        return hashlib.sha256(file("frontend/" + name).read_bytes()).hexdigest()

    imports = ("workspace", "tools", "editor", "selection")
    modules = {ENTRY_SOURCES[name][0]: "assets/" + ("Editor" if name == "editor" else name) + "-new.js" for name in imports}
    source_hashes = {name: hashed(name) for name in modules}
    # As in the real Vite output, shared chunks may have no "src" field.
    graph = {
        "index.html": {"file": "assets/index-new.js", "dynamicImports": ["workspace", "editor"],
                       "css": ["assets/base.css"]},
        "workspace": {"file": modules[ENTRY_SOURCES["workspace"][0]], "isDynamicEntry": True,
                      "dynamicImports": ["tools"], "assets": ["assets/template.xlsx"]},
        "tools": {"file": modules[ENTRY_SOURCES["tools"][0]], "isDynamicEntry": True},
        "editor": {"file": modules[ENTRY_SOURCES["editor"][0]], "isDynamicEntry": True,
                   "imports": ["selection"], "dynamicImports": ["ketcher"]},
        "selection": {"file": modules[ENTRY_SOURCES["selection"][0]]},
        "ketcher": {"file": "assets/ketcher.js", "src": "node_modules/ketcher-react/dist/editor.js"},
        TEMPLATE: {"file": "assets/template.xlsx", "src": TEMPLATE},
    }
    file("frontend/" + TEMPLATE)
    file("frontend/dist/.vite/manifest.json", json.dumps(graph))
    names = [item["file"] for item in graph.values()] + ["assets/base.css", "ketcher/indigo.wasm"]
    files = {name: hashed("dist/" + name) for name in names}
    index = file("frontend/dist/index.html", '<script src="/assets/index-new.js"></script>')
    files["index.html"] = hashlib.sha256(index.read_bytes()).hexdigest()
    file("frontend/dist/.vite/markush.json", json.dumps(dict(files=files, sources=source_hashes, modules=modules)))


def test_runtime_guides_keep_live_links_and_identify_source_only_paths():
    content = b"[test](../tests/fixture.py) [ui](frontend/tests/example.js) [ci](../.github/workflows/verify.yml) [app](../markush/app.py)"
    guide = package_update.runtime_guide(content).decode("utf8")
    assert "[app](../markush/app.py)" in guide
    assert guide.count("](") == 1
    assert all(name in guide for name in ("fixture.py", "example.js", "verify.yml"))


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    root = tmp_path / "program"

    def file(name, text="synthetic"):
        path = root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(text, encoding="utf8")
        return path

    for module in ("__init__", "__main__", "job_consent", "app", "case_retrieval", "workspace_advice"):
        file(f"markush/{module}.py")
    for module in ("__init__", "drawing", "edits", "formulas", "linked", "previews", "selection"):
        file(f"markush/stage1_api/{module}.py")
    file("markush/assets/generalization_rules.json", "{}")
    file("markush/substituents/matching/review.py")
    file("markush/substituents/matching/ports.json", "{}")
    monkeypatch.setattr(package_update, "RUNTIME_RESOURCES",
                        (*package_update.RUNTIME_RESOURCES, "markush/substituents/matching/ports.json"))
    for name in package_update.SDK_FILES:
        file("integrations/codebuddy-stage1/" + name)
    file("integrations/workbuddy/markush-review/SKILL.md")
    for name in package_update.ROOT_FILES:
        file(name)
    for name in (*package_update.RUNTIME_SCRIPTS, "update-existing.ps1", "update_program.py"):
        file("scripts/" + name)
    file("scripts/legacy_modules.json", "{}")
    for name in package_update.RUNTIME_DOCS:
        file("docs/" + name)
    file("requirements.txt", "fastapi==1")
    file("requirements-xlsx.txt", "openpyxl==1")
    file("wheels/openpyxl-1-test.whl")
    frontend_fixture(file)
    file("instance/lab.sqlite3")
    file("frontend/.env")
    file("frontend/dist/assets/old.js")
    file("frontend/dist/private.log")
    file("docs/internal-notes.md")
    file("UPDATE.md", "obsolete release notes")
    file("SPEC.md", "obsolete specification")
    file("docs/offline-deployment.md", "obsolete offline guide")
    file("markush/__pycache__/hot.pyc")
    for module in (package_offline, package_update):
        monkeypatch.setattr(module, "ROOT", root)
    monkeypatch.setattr(package_update, "ocr_runtime_files", lambda: [])
    monkeypatch.setattr("scripts.package_sources.tracked_paths", lambda _: {
        "frontend/src/molecules-template.xlsx", "scripts/legacy_modules.json",
    })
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
        assert update.read("legacy_modules.json") == b"{}"
        for line in update.read("MANIFEST.txt").decode("utf8").splitlines():
            name, size = line.split("\t")
            assert update.getinfo("app/" + name).file_size == int(size)
        assert "app/markush/assets/generalization_rules.json" in common
        assert "app/markush/substituents/matching/review.py" in common
        assert "app/markush/substituents/matching/ports.json" in common
        assert "app/frontend/src/molecules-template.xlsx" in setup.namelist()
        assert all(update.read(name) == setup.read(name) for name in common)
        for archive in (update, setup):
            assert not any(n.endswith(("old.js", "old.py", ".env", ".sqlite3", ".pyc", ".log", "internal-notes.md"))
                           for n in archive.namelist())
            hashes = json.loads(archive.read("app/runtime-files.json"))
            assert all(hashlib.sha256(archive.read("app/" + name)).hexdigest() == value
                       for name, value in hashes.items())


@pytest.mark.parametrize("missing", ["markush/stage1_api/drawing.py", "markush/assets/generalization_rules.json",
                                     "frontend/dist/assets/Editor-new.js", "frontend/dist/assets/index-new.js",
                                     "frontend/dist/assets/selection-new.js", "frontend/dist/assets/base.css",
                                     "frontend/dist/assets/template.xlsx", "frontend/dist/ketcher/indigo.wasm",
                                     "frontend/dist/assets/ketcher.js", "frontend/dist/.vite/manifest.json",
                                     "docs/DEPLOYMENT.md", "docs/BUSINESS_RULES.md",
                                     "integrations/codebuddy-stage1/chain-session.mjs"])
def test_incomplete_stage1_bundle_fails_before_creating_archive(tmp_path, runtime, monkeypatch, missing):
    tracked = {f.relative_to(runtime).as_posix() for f in runtime.rglob("*") if f.is_file()
               and "__pycache__" not in f.parts}
    monkeypatch.setattr(package_update, "tracked_paths", lambda root: tracked)
    (runtime / missing).unlink()
    target = tmp_path / "incomplete.zip"
    with pytest.raises(ValueError, match="Missing"):
        package_update.build(target, runtime / "wheels")
    with pytest.raises(ValueError, match="Missing"):
        package_offline.build(tmp_path / "seed.zip", target, runtime / "wheels")
    assert not target.exists()


@pytest.mark.parametrize("role", ENTRY_SOURCES)
def test_entries_can_move_independently(runtime, role):
    before, after = ENTRY_SOURCES[role]
    source = runtime / "frontend" / before
    target = runtime / "frontend" / after
    target.parent.mkdir(parents=True, exist_ok=True)
    source.rename(target)
    manifest = runtime / "frontend/dist/.vite/markush.json"
    data = json.loads(manifest.read_text())
    for field in ("modules", "sources"):
        data[field][after] = data[field].pop(before)
    manifest.write_text(json.dumps(data))
    package_update.runtime_files()
    target.write_text("source changed after build")
    with pytest.raises(ValueError, match="Stale frontend"):
        package_update.runtime_files()


def test_unreachable_chunk_and_damaged_file_do_not_count(runtime):
    graph = runtime / "frontend/dist/.vite/manifest.json"
    data = json.loads(graph.read_text())
    data["workspace"]["dynamicImports"] = []
    graph.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="frontend entry: tools"):
        package_update.runtime_files()
    data["workspace"]["dynamicImports"] = ["tools"]
    graph.write_text(json.dumps(data))
    (runtime / "frontend/dist/assets/tools-new.js").write_bytes(b"")
    with pytest.raises(ValueError, match="Damaged frontend"):
        package_update.runtime_files()


def test_unknown_files_and_untracked_modules_do_not_ship(runtime):
    secret = runtime / "markush/notes.json"
    secret.write_text("{}")
    with pytest.raises(ValueError, match="Unregistered"):
        package_update.runtime_files()
    secret.unlink()
    with pytest.raises(ValueError, match="Untracked"):
        package_sources(runtime, package_update.RUNTIME_RESOURCES, set())


def test_directory_link_cannot_escape_package(runtime, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "other.py").write_text("pass")
    link = runtime / "markush/unexpected"
    if os.name == "nt":
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                        "New-Item -ItemType Junction -Path $env:PKG_LINK -Target $env:PKG_OUTSIDE | Out-Null"],
                       env={**os.environ, "PKG_LINK": str(link), "PKG_OUTSIDE": str(outside)}, check=True)
    else:
        link.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="Unexpected link"):
        package_update.runtime_files()



def test_five_guides_and_legacy_paths_work_offline(tmp_path, runtime):
    package_update.build(tmp_path / "update.zip", runtime / "wheels")
    package_offline.build(tmp_path / "seed.zip", tmp_path / "setup.zip", runtime / "wheels")
    guides = {"app/README.md", "app/docs/DEPLOYMENT.md", "app/docs/BUSINESS_RULES.md",
              "app/docs/ARCHITECTURE.md", "app/docs/DEVELOPMENT.md"}
    for archive, entry in (("update.zip", "UPDATE.md"), ("setup.zip", "一键部署.md")):
        with ZipFile(tmp_path / archive) as bundle:
            assert guides <= set(bundle.namelist())
            for name in [entry, "app/SPEC.md", "app/DEPLOY.md", "app/UPDATE.md", "app/docs/offline-deployment.md"]:
                text = bundle.read(name).decode("utf-8")
                assert "obsolete" not in text
                target, = re.findall(r"\]\(([^)]*)\)", text)
                path = posixpath.normpath(posixpath.join(posixpath.dirname(name), target))
                expected = "BUSINESS_RULES.md" if name == "app/SPEC.md" else "DEPLOYMENT.md"
                assert path == "app/docs/" + expected
                assert bundle.read(path) == (runtime / "docs" / expected).read_bytes()


@pytest.mark.parametrize("mode", ["update", "setup"])
def test_double_omission_of_ketcher_file_and_inventory(runtime, tmp_path, mode):
    dist = runtime / "frontend/dist"
    index = dist / ".vite/markush.json"
    data = json.loads(index.read_text(encoding="utf8"))
    data["files"].pop("ketcher/indigo.wasm")
    (dist / "ketcher/indigo.wasm").unlink()
    index.write_text(json.dumps(data), encoding="utf8")
    target = tmp_path / "incomplete.zip"
    with pytest.raises(ValueError, match="Missing"):
        if mode == "update":
            package_update.build(target, runtime / "wheels")
        else:
            package_offline.build(tmp_path / "seed.zip", target, runtime / "wheels")
    assert not target.exists()


def test_development_companions_only_in_full_offline_bundle(runtime, tmp_path, monkeypatch):
    helpers = {
        ".github/pull_request_template.md", ".githooks/commit-msg", ".githooks/pre-commit",
        ".githooks/pre-push", ".githooks/reference-transaction", "frontend/quality/package.json",
        "frontend/quality/package-lock.json", "frontend/quality/eslint.config.mjs",
        "frontend/quality/tsconfig.json", "frontend/src/features/substituents/drawing/drawingTypes.d.ts",
    }
    for name in helpers:
        path = runtime / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("companion")
    monkeypatch.setattr("scripts.package_sources.tracked_paths", lambda _: helpers | {".githooks/local-notes"})
    package_update.build(tmp_path / "update.zip", runtime / "wheels")
    package_offline.build(tmp_path / "seed.zip", tmp_path / "setup.zip", runtime / "wheels")
    with ZipFile(tmp_path / "update.zip") as update, ZipFile(tmp_path / "setup.zip") as full:
        assert all("app/" + name in full.namelist() and "app/" + name not in update.namelist() for name in helpers)
        assert "app/.githooks/local-notes" not in full.namelist()
