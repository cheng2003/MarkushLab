"""One offline check for local development and the optional CI workflow."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
QUICK = (
    "test_dependency_directions", "test_compatibility",
    "test_stage1_boundaries", "test_quality_gates", "test_chemistry", "test_update_program", "test_export_compat",
    "test_stage1_transactions", "test_fragment_word", "test_runtime_packaging",
)


def run(*command: str, directory: Path = ROOT) -> None:
    print(">", *command, flush=True)
    subprocess.run(command, cwd=directory, check=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python-only", action="store_true", help="skip Node tests and the UI build")
    parser.add_argument("--quality", action="store_true", help="also run the developer-only static checks")
    parser.add_argument("--junitxml", type=Path, help="retain executed Python case results")
    args = parser.parse_args()
    for key in list(os.environ):
        if key.startswith(("WORKBUDDY_", "DEEPSEEK_", "MARKUSH_")):
            del os.environ[key]
    os.environ.update(MARKUSH_LOCAL_ONLY="1", PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
    if args.quality:
        run(sys.executable, "-m", "scripts.check_quality", *(["--python-only"] if args.python_only else []))
    cases = []
    for name in QUICK:
        path, = (ROOT / "tests").rglob(name + ".py")
        cases.append(str(path.relative_to(ROOT)))
    report = ["-p", "scripts.pytest_evidence", "--junitxml", str(args.junitxml)] if args.junitxml else []
    run(sys.executable, "-m", "pytest", "-q", "-ra", *cases, *report)
    if not args.python_only:
        frontend = ROOT / "frontend"
        files = sorted(p.as_posix() for p in (frontend / "unit").glob("*.test.*"))
        if not files:
            raise SystemExit("Missing frontend unit tests")
        run("node", "--test", "--test-reporter=tap", *files, directory=frontend)
        run(shutil.which("npm") or "npm", "run", "build", directory=frontend)


if __name__ == "__main__":
    main()
