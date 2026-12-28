"""Run static checks without formatting sources or installing packages."""

from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
FRONT = ROOT / "frontend"
TOOLS = Path("quality/node_modules")
RUFF = [sys.executable, "-m", "ruff", "check", "--no-cache", "markush", "scripts", "tests"]


def findings(command: list[str], directory: Path) -> list[dict]:
    result = subprocess.run(command, cwd=directory, text=True, encoding="utf8", stdout=subprocess.PIPE)
    if result.returncode not in (0, 1) or not result.stdout:
        raise SystemExit(f"Check failed to run: {command[0]}")
    return json.loads(result.stdout)


def debt(python_only: bool) -> Counter[str]:
    issues = Counter()
    findings_py = findings([*RUFF, "--select", "F401,F811", "--output-format=json"], ROOT)
    for item in findings_py:
        name = Path(item["filename"]).relative_to(ROOT).as_posix()
        issues[f"{name} {item['code']} {item['message']}"] += 1
    if python_only:
        return issues
    results = findings(
        [
            "node",
            str(TOOLS / "eslint/bin/eslint.js"),
            "--config",
            "quality/eslint.config.mjs",
            "src",
            "unit",
            "--format",
            "json",
        ],
        FRONT,
    )
    failures = []
    for entry in results:
        name = Path(entry["filePath"]).relative_to(ROOT).as_posix()
        for msg in entry["messages"]:
            key = f"{name} {msg['ruleId']} {msg['message']}"
            if msg["severity"] == 2:
                failures.append(f"{name}:{msg['line']} {msg['message']}")
            else:
                issues[key] += 1
    if failures:
        raise SystemExit("\n".join(failures))
    return issues


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python-only", action="store_true")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--freeze", type=Path)
    group.add_argument("--compare", type=Path)
    parser.add_argument("--source-base", help="Run all JS/JSX diagnostics against this Git commit")
    args = parser.parse_args()
    if args.source_base and (not args.compare or args.python_only):
        parser.error("--source-base requires a full --compare")
    if args.source_base:
        subprocess.run(
            [sys.executable, str(FRONT / "quality/check-new.py"), "--base", args.source_base],
            cwd=ROOT,
            check=True,
        )
    subprocess.run(RUFF, cwd=ROOT, check=True)
    current = debt(args.python_only)
    if not args.python_only:
        subprocess.run(
            ["node", str(TOOLS / "typescript/bin/tsc"), "-p", "quality/tsconfig.json"],
            cwd=FRONT,
            check=True,
        )
        drawing = Path("src/features/substituents/drawing")
        subprocess.run(
            [
                "node",
                str(TOOLS / "prettier/bin/prettier.cjs"),
                "--check",
                "quality/eslint.config.mjs",
                "quality/tsconfig.json",
                str(drawing / "drawingTypes.d.ts"),
                str(drawing / "drawingStatus.js"),
                str(drawing / "drawingDecisions.js"),
            ],
            cwd=FRONT,
            check=True,
        )
    print(f"Review findings (includes compatibility exports and pytest fixtures): {current.total()}")
    if args.freeze:
        with args.freeze.open("x", encoding="utf8") as handle:
            json.dump(dict(python_only=args.python_only, issues=current), handle, indent=2, sort_keys=True)
    if args.compare:
        baseline = json.loads(args.compare.read_text(encoding="utf8"))
        if baseline["python_only"] != args.python_only:
            parser.error("Quality check scopes differ")
        added = current - Counter(baseline["issues"])
        if added:
            raise SystemExit("Additional findings:\n" + "\n".join(sorted(added)))


if __name__ == "__main__":
    main()
