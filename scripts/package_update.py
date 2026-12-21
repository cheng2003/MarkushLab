"""Build a runtime update bundle for an existing MarkushLab deployment.

The bundle keeps the `app/` layout used by UPDATE.md. The root update script
backs up the deployment and copies the new program files into place.
Virtualenvs, node_modules, test data and business data are never included.
"""
import argparse
import hashlib
import re
from datetime import date
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
ROOT_FILES = ("README.md", "SPEC.md", "requirements.txt", "requirements-dev.txt", "requirements-xlsx.txt")
RUNTIME_SCRIPTS = ("embed_chemdraw.ps1", "pdf_ocr.ps1", "setup-offline.ps1", "start.ps1",
                   "workspace-runtime.ps1", "start-release.ps1")
RUNTIME_DOCS = ("offline-deployment.md",)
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
    return sorted(set(required + libraries))


def xlsx_wheels(directory: Path):
    for line in (ROOT / "requirements-xlsx.txt").read_text(encoding="utf-8").splitlines():
        name, version = line.split("==", 1)
        files = sorted(directory.glob(f"{name.replace('-', '_')}-{version}-*.whl"))
        if len(files) != 1:
            raise ValueError(f"Expected one offline wheel for {line} in {directory}.")
        yield files[0]


def runtime_files(frontend=None):
    """Return (source, archive-relative path) pairs for both installation modes."""
    frontend = frontend or ROOT / "frontend" / "dist"
    required = [
        "markush/__init__.py", "markush/__main__.py", "markush/app.py", "markush/job_consent.py",
        "markush/assets/generalization_rules.json", "integrations/workbuddy/markush-review/SKILL.md",
        "UPDATE.md", *ROOT_FILES,
        *("markush/stage1_api/" + part + ".py" for part in
          ("__init__", "drawing", "edits", "formulas", "linked", "previews", "selection")),
        *("integrations/codebuddy-stage1/" + name for name in SDK_FILES),
        *("scripts/" + name for name in RUNTIME_SCRIPTS),
        *("docs/" + name for name in RUNTIME_DOCS),
    ]
    missing = [name for name in required if not (ROOT / name).is_file()]
    if missing:
        raise ValueError("Missing runtime files: " + ", ".join(missing))
    files = [ROOT / name for name in required]
    files.extend((ROOT / "markush").glob("*.py"))
    files.extend((ROOT / "markush/stage1_api").glob("*.py"))
    files.extend(ocr_runtime_files())
    paths = {file.relative_to(ROOT).as_posix(): file for file in files}
    index = frontend / "index.html"
    if not index.is_file():
        raise ValueError("Build the frontend before packaging.")
    assets = re.findall(r'(?:src|href)="/(assets/[^"]+)"', index.read_text(encoding="utf-8"))
    if not assets or any(not (frontend / name).is_file() for name in assets):
        raise ValueError("Missing frontend entry assets.")
    for chunk in ("DesignWorkspace", "ProjectTools", "Editor", "CanvasSelection"):
        if not any((frontend / "assets").glob(chunk + "-*.js")):
            raise ValueError("Missing lazy frontend chunk: " + chunk)
    for file in frontend.rglob("*"):
        if file.is_file():
            paths["frontend/dist/" + file.relative_to(frontend).as_posix()] = file
    return [(paths[name], name) for name in sorted(paths)]


def build(destination: Path, wheel_directory: Path = DEFAULT_XLSX_WHEELS, *, frontend=None):
    runtime = runtime_files(frontend)
    if not (ROOT / "scripts/update-existing.ps1").is_file():
        raise ValueError("Missing update script.")
    wheels = list(xlsx_wheels(wheel_directory))
    destination.parent.mkdir(parents=True, exist_ok=True)
    manifest = []
    with ZipFile(destination, "w", compression=ZIP_DEFLATED, compresslevel=3) as bundle:
        bundle.write(ROOT / "UPDATE.md", "UPDATE.md")
        bundle.write(ROOT / "scripts" / "update-existing.ps1", "update.ps1")
        for wheel in wheels:
            bundle.write(wheel, "wheels/" + wheel.name)
        for path, relative in runtime:
            bundle.write(path, "app/" + relative)
            manifest.append(f"{relative}\t{path.stat().st_size}")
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
