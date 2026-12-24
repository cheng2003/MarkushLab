"""Build an offline installer using the Python installer and wheels from a prior bundle."""

import argparse
import re
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

if __package__:
    from .package_update import DEFAULT_XLSX_WHEELS, guide_link, runtime_files, write_runtime, xlsx_wheels
    from .package_sources import offline_sources, source_file
else:
    from package_sources import offline_sources, source_file
    from package_update import DEFAULT_XLSX_WHEELS, guide_link, runtime_files, write_runtime, xlsx_wheels

ROOT = Path(__file__).resolve().parents[1]


def build(source: Path, destination: Path, wheel_directory: Path = DEFAULT_XLSX_WHEELS, *, frontend=None):
    runtime = runtime_files(frontend)
    sources = offline_sources(ROOT)
    program = source_file(ROOT, 'scripts/update_program.py')
    wheels = {"wheels/" + wheel.name: wheel for wheel in xlsx_wheels(wheel_directory)}
    with ZipFile(source) as previous:
        dependencies = [
            entry for entry in previous.namelist()
            if entry == "python-3.12.10-amd64.exe"
            or re.fullmatch(r"wheels/[A-Za-z0-9_.+-]+\.whl", entry)
        ]
        if not any(entry.endswith(".exe") for entry in dependencies) or not any(
            entry.endswith(".whl") for entry in dependencies
        ):
            raise ValueError("The source bundle must include the Python installer and offline wheels.")

        for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
            if "==" not in line:
                continue
            name, version = line.split("==")
            prefix = "wheels/" + name.replace("-", "_") + "-" + version + "-"
            if not any(entry.startswith(prefix) for entry in dependencies):
                raise ValueError("Missing offline dependency: " + line)
        with ZipFile(destination, "x", compression=ZIP_DEFLATED, compresslevel=3) as bundle:
            for entry in dependencies:
                if entry not in wheels:
                    bundle.writestr(entry, previous.read(entry))
            for entry, wheel in wheels.items():
                bundle.write(wheel, entry)

            setup = ROOT / "scripts" / "setup-offline.ps1"
            bundle.writestr("setup.ps1", setup.read_text(encoding="utf-8-sig").encode("utf-8-sig"))
            bundle.writestr("一键部署.md", guide_link("一键部署.md", "app/docs/DEPLOYMENT.md"))

            bundle.write(program, "update_program.py")
            write_runtime(bundle, runtime)
            included = {name for _, name in runtime}
            for name, path in sources.items():
                if name not in included:
                    bundle.write(path, "app/" + name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--frontend", type=Path)
    parser.add_argument("--xlsx-wheels", type=Path, default=DEFAULT_XLSX_WHEELS)
    args = parser.parse_args()
    build(args.source, args.destination, args.xlsx_wheels, frontend=args.frontend)
