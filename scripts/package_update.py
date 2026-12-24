"""Build a runtime update bundle for an existing MarkushLab deployment.

The bundle keeps the documented `app/` layout and legacy offline entry points. The root update script
backs up the deployment and copies the new program files into place.
Virtualenvs, node_modules, test data and business data are never included.
"""
import argparse
import hashlib
import json
import posixpath
import re
from datetime import date
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

if __package__:
    from .package_frontend import frontend_files
    from .package_sources import checked_path, package_sources, source_file, tracked_paths
else:
    from package_frontend import frontend_files
    from package_sources import checked_path, package_sources, source_file, tracked_paths

ROOT = Path(__file__).resolve().parents[1]
ROOT_FILES = ("README.md", "requirements.txt", "requirements-dev.txt", "requirements-xlsx.txt")
RUNTIME_SCRIPTS = ("embed_chemdraw.ps1", "pdf_ocr.ps1", "setup-offline.ps1", "start.ps1",
                   "workspace-runtime.ps1", "start-release.ps1")
RUNTIME_DOCS = ("ARCHITECTURE.md", "BUSINESS_RULES.md", "DEVELOPMENT.md", "DEPLOYMENT.md")
DOCUMENT_LINKS = {
    "SPEC.md": "docs/BUSINESS_RULES.md",
    "UPDATE.md": "docs/DEPLOYMENT.md",
    "DEPLOY.md": "docs/DEPLOYMENT.md",
    "docs/offline-deployment.md": "docs/DEPLOYMENT.md",
}
RUNTIME_RESOURCES = ("markush/assets/generalization_rules.json",)
SDK_FILES = ("query.mjs", "chain-session.mjs", "package.json", "package-lock.json")
DEFAULT_XLSX_WHEELS = ROOT / "dist" / "xlsx-wheels"
OCR_RUNTIME = ROOT / "dist" / "ocr-runtime"
OCR_REQUIRED = ("tesseract.exe", "libtesseract-5.dll", "TESSERACT-LICENSE", "tessdata/eng.traineddata",
                "tessdata/chi_sim.traineddata", "tessdata/configs/tsv", "tessdata/LICENSE")


def ocr_runtime_files():
    required = [OCR_RUNTIME / name for name in OCR_REQUIRED]
    libraries = sorted(path for path in OCR_RUNTIME.glob("*.dll") if path.is_file())
    missing = [str(path.relative_to(ROOT)) for path in required if not path.is_file()]
    if missing or not libraries:
        raise ValueError("Incomplete local OCR runtime: " + (", ".join(missing) or "DLLs missing"))
    for file in required + libraries:
        source_file(OCR_RUNTIME, file.relative_to(OCR_RUNTIME).as_posix())
    return sorted(set(required + libraries))


def xlsx_wheels(directory: Path):
    for line in (ROOT / "requirements-xlsx.txt").read_text(encoding="utf-8").splitlines():
        name, version = line.split("==", 1)
        files = sorted(directory.glob(f"{name.replace('-', '_')}-{version}-*.whl"))
        if len(files) != 1:
            raise ValueError(f"Expected one offline wheel for {line} in {directory}.")
        yield source_file(directory, files[0].name)


def runtime_files(frontend=None):
    """Return (source, archive-relative path) pairs for both installation modes."""
    frontend = frontend or checked_path(ROOT, "frontend/dist")
    required = [
        "markush/__init__.py", "markush/__main__.py", "markush/app.py", "markush/workspace_advice.py",
        "markush/case_retrieval.py", "integrations/workbuddy/markush-review/SKILL.md",
        *ROOT_FILES,
        *("integrations/codebuddy-stage1/" + name for name in SDK_FILES),
        *("scripts/" + name for name in RUNTIME_SCRIPTS),
        *("docs/" + name for name in RUNTIME_DOCS),
    ]
    paths = {name: source_file(ROOT, name) for name in required}
    tracked = tracked_paths(ROOT)
    if tracked is not None and paths.keys() - tracked:
        raise ValueError("Untracked runtime input: " + ", ".join(sorted(paths.keys() - tracked)))
    paths.update(package_sources(ROOT, RUNTIME_RESOURCES, tracked))
    for file in ocr_runtime_files():
        paths[file.relative_to(ROOT).as_posix()] = file
    paths.update(frontend_files(ROOT, frontend))
    if len(set(name.casefold() for name in paths)) != len(paths):
        raise ValueError("Ambiguous runtime paths on Windows.")
    return [(paths[name], name) for name in sorted(paths)]


def guide_link(name, destination):
    """Resolve from the actual archive location, not from the source tree."""
    target = posixpath.relpath(destination, posixpath.dirname(name) or ".")
    label = "业务规则与验收" if destination.endswith("BUSINESS_RULES.md") else "安装、更新、备份与回退"
    return f"# MarkushLab\n\n请打开随包提供的[《{label}》]({target})。离线阅读路径为 `{target}`。\n".encode("utf-8")


def runtime_guide(data: bytes) -> bytes:
    """An update has no development tree. Show source-only references as paths."""
    source = data.decode("utf8")
    pattern = r"\[([^\]]+)\]\(((?:\.\./)?(?:tests/|frontend/tests/|\.github/)[^)]*)\)"
    return re.sub(pattern, r"\1（源码 `\2`）", source).encode("utf8")


def write_runtime(bundle, runtime):
    """Both installers track the same managed files for subsequent safe upgrades."""
    managed = {}
    for path, name in runtime:
        payload = path.read_bytes()
        if name in {"README.md", *("docs/" + item for item in RUNTIME_DOCS)}:
            payload = runtime_guide(payload)
        bundle.writestr("app/" + name, payload)
        managed[name] = hashlib.sha256(payload).hexdigest()
    for name, target in DOCUMENT_LINKS.items():
        payload = guide_link(name, target)
        bundle.writestr("app/" + name, payload)
        managed[name] = hashlib.sha256(payload).hexdigest()
    bundle.writestr("app/runtime-files.json", json.dumps(managed, indent=2, sort_keys=True))


def build(destination: Path, wheel_directory: Path = DEFAULT_XLSX_WHEELS, *, frontend=None):
    runtime = runtime_files(frontend)
    updater = source_file(ROOT, "scripts/update-existing.ps1")
    program = source_file(ROOT, "scripts/update_program.py")
    legacy = source_file(ROOT, "scripts/legacy_modules.json")
    wheels = list(xlsx_wheels(wheel_directory))
    destination.parent.mkdir(parents=True, exist_ok=True)
    manifest = []
    with ZipFile(destination, "w", compression=ZIP_DEFLATED, compresslevel=3) as bundle:
        bundle.writestr("UPDATE.md", guide_link("UPDATE.md", "app/docs/DEPLOYMENT.md"))
        bundle.write(updater, "update.ps1")
        bundle.write(program, "update_program.py")
        bundle.write(legacy, "legacy_modules.json")
        for wheel in wheels:
            bundle.write(wheel, "wheels/" + wheel.name)
        write_runtime(bundle, runtime)
        for _, relative in runtime:
            manifest.append(f"{relative}\t{bundle.getinfo('app/' + relative).file_size}")
        for name, target in DOCUMENT_LINKS.items():
            manifest.append(f"{name}\t{len(guide_link(name, target))}")
        bundle.writestr("MANIFEST.txt", "\n".join(manifest) + "\n")
    digest = hashlib.sha256(destination.read_bytes()).hexdigest()
    destination.with_suffix(".sha256").write_text(
        f"{digest}  {destination.name}\n", encoding="ascii")
    print(f"built {destination} ({destination.stat().st_size:,} bytes, {len(manifest)} files)")
    print(f"sha256 {digest}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", nargs="?", type=Path,
                        default=ROOT / "dist" / f"MarkushLab-update-{date.today():%Y%m%d}.zip")
    parser.add_argument("--frontend", type=Path)
    parser.add_argument("--xlsx-wheels", type=Path, default=DEFAULT_XLSX_WHEELS)
    args = parser.parse_args()
    build(args.destination, args.xlsx_wheels, frontend=args.frontend)
