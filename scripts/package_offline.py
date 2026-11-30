"""Build an offline installer using the Python installer and wheels from a prior bundle."""

import argparse
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

if __package__:
    from .package_update import DEFAULT_XLSX_WHEELS, ocr_runtime_files, xlsx_wheels
else:
    from package_update import DEFAULT_XLSX_WHEELS, ocr_runtime_files, xlsx_wheels

ROOT = Path(__file__).resolve().parents[1]


def build(source: Path, destination: Path, wheel_directory: Path = DEFAULT_XLSX_WHEELS):
    frontend = ROOT / "frontend" / "dist"
    if not (frontend / "index.html").is_file():
        raise ValueError("Build the frontend before packaging.")
    wheels = {"wheels/" + wheel.name: wheel for wheel in xlsx_wheels(wheel_directory)}
    ocr_files = ocr_runtime_files()
    with ZipFile(source) as previous:
        dependencies = [
            entry for entry in previous.namelist()
            if entry == "python-3.12.10-amd64.exe"
            or entry.startswith("wheels/") and entry.count("/") == 1 and entry.endswith(".whl")
        ]
        if not any(entry.endswith(".exe") for entry in dependencies) or not any(
            entry.endswith(".whl") for entry in dependencies
        ):
            raise ValueError("The source bundle must include the Python installer and offline wheels.")

        with ZipFile(destination, "x", compression=ZIP_DEFLATED, compresslevel=3) as bundle:
            for entry in dependencies:
                if entry not in wheels:
                    bundle.writestr(entry, previous.read(entry))
            for entry, wheel in wheels.items():
                bundle.write(wheel, entry)

            setup = ROOT / "scripts" / "setup-offline.ps1"
            bundle.writestr("setup.ps1", setup.read_text(encoding="utf-8-sig").encode("utf-8-sig"))
            guide = ROOT / "docs" / "offline-deployment.md"
            bundle.write(guide, "一键部署.md")
            bundle.write(guide, "app/DEPLOY.md")

            files = {"README.md", "SPEC.md", "requirements.txt", "requirements-dev.txt", "requirements-xlsx.txt"}
            for pattern in ("markush/*.py", "scripts/*.py", "scripts/*.ps1", "docs/*.md", "tests/*.py"):
                files.update(path.relative_to(ROOT).as_posix() for path in ROOT.glob(pattern))
            files.update(path.relative_to(ROOT).as_posix()
                         for path in (ROOT / "frontend" / "src").rglob("*") if path.is_file())
            for entry in previous.namelist():
                # Keep the existing source and synthetic fixtures. Instance data
                # never belongs to the install package.
                if not entry.endswith("/") and entry.startswith(("app/frontend/", "app/tests/fixtures/", "app/integrations/")):
                    if not entry.startswith("app/frontend/dist/"):
                        files.add(entry.removeprefix("app/"))
            files.update(path.relative_to(ROOT).as_posix() for path in frontend.rglob("*") if path.is_file())
            files.update(path.relative_to(ROOT).as_posix() for path in ocr_files)
            for name in sorted(files):
                bundle.write(ROOT / name, "app/" + name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--xlsx-wheels", type=Path, default=DEFAULT_XLSX_WHEELS)
    args = parser.parse_args()
    build(args.source, args.destination, args.xlsx_wheels)
