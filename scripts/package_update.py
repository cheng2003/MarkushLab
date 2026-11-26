"""Build a runtime update bundle for an existing MarkushLab deployment.

The bundle keeps the `app/` layout used by UPDATE.md. The root update script
backs up the deployment and copies the new program files into place.
Virtualenvs, node_modules, test data and business data are never included.
"""
import argparse
import hashlib
from datetime import date
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
ROOT_FILES = ("README.md", "SPEC.md", "requirements.txt", "requirements-dev.txt")
RUNTIME_SCRIPTS = ("embed_chemdraw.ps1", "pdf_ocr.ps1", "setup-offline.ps1", "start.ps1")
RUNTIME_DOCS = ("offline-deployment.md",)
SDK_FILES = ("query.mjs", "package.json", "package-lock.json")


def runtime_files():
    files = [path for path in (ROOT / "markush").glob("*.py") if path.is_file()]
    files += [path for path in (ROOT / "frontend" / "dist").rglob("*") if path.is_file()]
    files += [ROOT / "integrations" / "codebuddy-stage1" / name for name in SDK_FILES]
    files.append(ROOT / "integrations" / "workbuddy" / "markush-review" / "SKILL.md")
    files.append(ROOT / "UPDATE.md")
    files += [ROOT / "scripts" / name for name in RUNTIME_SCRIPTS]
    files += [ROOT / name for name in ROOT_FILES if (ROOT / name).is_file()]
    files += [ROOT / "docs" / name for name in RUNTIME_DOCS]
    return sorted({path for path in files if path.is_file()})


def build(destination: Path):
    if not (ROOT / "frontend" / "dist" / "index.html").is_file():
        raise ValueError("Build the frontend before packaging.")
    if not (ROOT / "UPDATE.md").is_file():
        raise ValueError("Write UPDATE.md before packaging.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    manifest = []
    with ZipFile(destination, "w", compression=ZIP_DEFLATED, compresslevel=3) as bundle:
        bundle.write(ROOT / "UPDATE.md", "UPDATE.md")
        bundle.write(ROOT / "scripts" / "update-existing.ps1", "update.ps1")
        for path in runtime_files():
            relative = path.relative_to(ROOT).as_posix()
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
    build(parser.parse_args().destination)
