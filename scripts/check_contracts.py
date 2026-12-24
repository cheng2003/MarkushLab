"""Freeze reproducible API, test and client asset inventories outside the application."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def snapshot() -> dict[str, Any]:
    os.environ["MARKUSH_LOCAL_ONLY"] = "1"
    from markush.app import create_app

    with tempfile.TemporaryDirectory() as folder:
        base = Path(folder)
        app = create_app(data_dir=base / "data", static_dir=base / "static", run_worker=False)
        contract = app.openapi()
    collected = subprocess.check_output(
        [sys.executable, "-m", "pytest", "-q", "--collect-only", "tests"],
        cwd=ROOT, text=True, encoding="utf8", env=dict(os.environ, PYTHONUTF8="1"),
    )
    nodes = sorted(line for line in collected.splitlines() if line.startswith("tests/") and "::" in line)
    if not nodes or not contract["paths"]:
        raise RuntimeError("Empty inventory")
    assets = sorted(str(p.relative_to(ROOT).as_posix()) for folder in ("markush/assets", "frontend/src")
                    for p in (ROOT / folder).rglob("*") if p.suffix in {".json", ".xlsx", ".svg", ".png"})
    return {"api": contract, "tests": nodes, "assets": assets}


def check(baseline: dict, current: dict) -> list[str]:
    errors = []
    if current["api"] != baseline["api"]:
        errors.append("API contract changed")
    for key in ("assets", "tests"):
        for missing in sorted(set(baseline[key]) - set(current[key])):
            errors.append(f"Missing {key}: {missing}")
    return errors


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--freeze", type=Path)
    mode.add_argument("--compare", type=Path)
    args = parser.parse_args()
    result = snapshot()
    if args.freeze:
        with args.freeze.open("x", encoding="utf8") as handle:
            json.dump(result, handle, ensure_ascii=False, indent=2, sort_keys=True)
    else:
        errors = check(json.loads(args.compare.read_text(encoding="utf8")), result)
        if errors:
            raise SystemExit("\n".join(errors))
    print(len(result["api"]["paths"]), "paths,", len(result["tests"]), "tests,", len(result["assets"]), "assets")


if __name__ == "__main__":
    main()
