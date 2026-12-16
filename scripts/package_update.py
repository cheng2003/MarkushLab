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
ROOT_FILES = ("README.md", "SPEC.md", "requirements.txt", "requirements-dev.txt", "requirements-xlsx.txt")
RUNTIME_SCRIPTS = ("embed_chemdraw.ps1", "pdf_ocr.ps1", "setup-offline.ps1", "start.ps1")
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


def runtime_files():
    files = [path for path in (ROOT / "markush").glob("*.py") if path.is_file()]
    files += list((ROOT / "markush" / "stage1_api").glob("*.py"))
    files.append(ROOT / "markush" / "assets" / "generalization_rules.json")
    files += [path for path in (ROOT / "frontend" / "dist").rglob("*") if path.is_file()]
    files += [ROOT / "integrations" / "codebuddy-stage1" / name for name in SDK_FILES]
    files.append(ROOT / "integrations" / "workbuddy" / "markush-review" / "SKILL.md")
    files.append(ROOT / "UPDATE.md")
    files += [ROOT / "scripts" / name for name in RUNTIME_SCRIPTS]
    files += [ROOT / name for name in ROOT_FILES if (ROOT / name).is_file()]
    files += [ROOT / "docs" / name for name in RUNTIME_DOCS]
    files += ocr_runtime_files()
    return sorted({path for path in files if path.is_file()})


def build(destination: Path, wheel_directory: Path = DEFAULT_XLSX_WHEELS):
    if not (ROOT / "frontend" / "dist" / "index.html").is_file():
        raise ValueError("Build the frontend before packaging.")
    if not (ROOT / "UPDATE.md").is_file():
        raise ValueError("Write UPDATE.md before packaging.")
    wheels = list(xlsx_wheels(wheel_directory))
    destination.parent.mkdir(parents=True, exist_ok=True)
    manifest = []
    with ZipFile(destination, "w", compression=ZIP_DEFLATED, compresslevel=3) as bundle:
        bundle.write(ROOT / "UPDATE.md", "UPDATE.md")
        bundle.write(ROOT / "scripts" / "update-existing.ps1", "update.ps1")
        for wheel in wheels:
            bundle.write(wheel, "wheels/" + wheel.name)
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
    parser.add_argument("--xlsx-wheels", type=Path, default=DEFAULT_XLSX_WHEELS)
    args = parser.parse_args()
    build(args.destination, args.xlsx_wheels)
