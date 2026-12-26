"""Plan from Git, then run offline checks on disposable snapshots of committed code."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable
GUIDES = {
    "README.md",
    "AGENTS.md",
    *(f"docs/{name}.md" for name in ("DEVELOPMENT", "DEPLOYMENT", "ARCHITECTURE", "BUSINESS_RULES")),
}
CORE = [
    "tests/projects/test_workspace_consent.py",
    "tests/projects/test_workspace_recovery.py",
    "tests/revisions/test_structure_locks.py",
    "tests/agents/test_model_policy.py",
    "tests/engineering/test_trial_isolation.py",
    "tests/chemistry/test_input_chirality.py",
    "tests/delivery/test_word_delivery.py",
    "tests/substituents/test_fragment_choices.py",
    "tests/revisions/test_stage_01.py::test_upload_and_calculate_stage1_csv",
]


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, env=offline()).decode("utf8").rstrip("\n")


def risk_for(names):
    paths = set(names) - GUIDES
    if not paths:
        return "light"
    if all(
        name in {"scripts/workflow.py", "scripts/reviews.py"}
        or re.fullmatch(r"tests/engineering/test_workflow_\w+\.py|frontend/src/styles/[^/]+\.css", name)
        for name in paths
    ):
        return "normal"
    return "core"


def plan(base):
    def rev(ref):
        return git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}")

    target, head = rev(base), rev("HEAD")
    fork = git("merge-base", target, head)

    def paths(*args):
        return sorted(filter(None, git(*args).split("\0")))

    diff = ("diff", "--no-renames", "--name-only", "-z", "--ignore-submodules=none")
    changes = dict(
        committed=paths(*diff, fork, head),
        staged=paths(*diff, "--cached", head),
        unstaged=paths(*diff),
        untracked=paths("ls-files", "--others", "--exclude-standard", "-z"),
    )
    names = sorted(set().union(*changes.values()))
    risk = risk_for(names)
    steps = ["guides", "boundaries", "workflow"]
    if risk != "light":
        steps += ["quality-base", "contracts-base", "quality-delta", "contracts-delta", "verify"]
    if risk == "core":
        steps += ["synthetic"]
    if risk == "core" or any(name.startswith("frontend/") for name in names):
        steps += ["browser"]
    return dict(
        target=target,
        base=fork,
        head=head,
        tree=git("rev-parse", head + "^{tree}"),
        changes=changes,
        risk=risk,
        steps=steps,
    )


def ready(info):
    if any(info["changes"][key] for key in ("staged", "unstaged", "untracked")):
        raise ValueError("Commit changes in a clean development worktree before recording evidence")
    if info["base"] != info["target"] or not info["changes"]["committed"]:
        raise ValueError("Need a nonempty candidate based on the specified target")
    for path in info["changes"]["committed"]:
        if path.lower().startswith(("datasets/", "instance/")) or Path(path).name.startswith(".env"):
            raise ValueError("Private inputs require separate review")


def new_folder(folder):
    roots = [
        ROOT,
        *(
            Path(line[9:])
            for line in git("worktree", "list", "--porcelain", "-z").split("\0")
            if line.startswith("worktree ")
        ),
    ]
    if any(folder.resolve().is_relative_to(root.resolve()) for root in roots):
        raise ValueError("Evidence belongs outside all checkouts")
    folder.mkdir(parents=True, exist_ok=False)


def offline():
    keep = {
        "PATH",
        "SYSTEMROOT",
        "SYSTEMDRIVE",
        "COMSPEC",
        "PATHEXT",
        "TEMP",
        "TMP",
        "WINDIR",
        "USERPROFILE",
        "LOCALAPPDATA",
        "APPDATA",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "PROGRAMDATA",
        "HOME",
        "HOMEDRIVE",
        "HOMEPATH",
        "USERNAME",
        "OS",
        "NUMBER_OF_PROCESSORS",
    }
    env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    return dict(
        env,
        MARKUSH_LOCAL_ONLY="1",
        PYTHONUTF8="1",
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONNOUSERSITE="1",
        npm_config_offline="true",
        npm_config_audit="false",
    )


@contextmanager
def snapshot(sha, *, frontend, parent):
    """Export only development inputs. Never run builds in the source checkout."""
    with TemporaryDirectory(prefix="ml-", dir=parent) as temp:
        path = Path(temp) / "src"
        archive = Path(temp) / "source.zip"
        git(
            "archive",
            "--format=zip",
            "-o",
            str(archive),
            sha,
            "--",
            ".",
            ":(exclude)datasets",
            ":(exclude)instance",
            ":(exclude)dist",
            ":(exclude)frontend/dist",
        )
        with ZipFile(archive) as z:
            z.extractall(path)
        if frontend:
            for name in ("frontend/node_modules", "frontend/quality/node_modules", ".venv"):
                source = ROOT / name
                if name == ".venv" and not source.exists():
                    continue
                if not source.is_dir():
                    raise ValueError(f"Missing dependency directory {name}")
                if os.name == "nt":
                    import _winapi

                    _winapi.CreateJunction(str(source), str(path / name))
                else:
                    (path / name).symlink_to(source, target_is_directory=True)
        yield path


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def execute(name, command, cwd, folder, timeout=900):
    log = folder / (name + ".log")
    start = monotonic()
    code = None
    with log.open("xb") as file, TemporaryDirectory(dir=folder, prefix="tmp-") as temp:
        env = dict(offline(), TEMP=temp, TMP=temp, TMPDIR=temp)
        with subprocess.Popen(
            command,
            cwd=cwd,
            env=env,
            stdout=file,
            stderr=subprocess.STDOUT,
            start_new_session=os.name != "nt",
        ) as proc:
            try:
                code = proc.wait(timeout=timeout)
                status = "passed" if code == 0 else "failed"
            except subprocess.TimeoutExpired:
                if os.name == "nt":
                    subprocess.run(
                        [
                            str(Path(os.environ["SystemRoot"]) / "System32/taskkill.exe"),
                            "/F",
                            "/T",
                            "/PID",
                            str(proc.pid),
                        ],
                        env=env,
                        stdout=file,
                        stderr=subprocess.STDOUT,
                    )
                else:
                    import signal

                    os.killpg(proc.pid, signal.SIGKILL)
                if proc.poll() is None:
                    proc.kill()
                status = "timeout"
    body = log.read_text(encoding="utf8", errors="replace")
    if (
        not code
        and status == "passed"
        and re.search(
            r"\b[1-9]\d* (?:skipped|xfailed|xpassed|flaky)\b|(?:#|ℹ) (?:skipped|todo) [1-9]|# (?:SKIP|TODO)\b",
            body,
        )
    ):
        status = "skipped"
    return dict(
        name=name,
        command=list(map(str, command)),
        status=status,
        exit=code,
        seconds=round(monotonic() - start, 2),
        log=log.name,
        sha256=digest(log),
    )


def checks(info, folder, current, baseline):
    def module(name, *args):
        return [PY, "-m", name, *args]

    yield "guides", current, module("pytest", "-q", "-ra", "tests/engineering/test_quality_gates.py")
    yield (
        "boundaries",
        current,
        module("pytest", "-q", "-ra", "tests/engineering/test_dependency_directions.py"),
    )
    tests = sorted((current / "tests/engineering").glob("test_workflow_*.py"))
    if not tests:
        raise ValueError("Missing workflow regression tests")
    yield "workflow", current, module("pytest", "-q", "-ra", *[str(t.relative_to(current)) for t in tests])
    if info["risk"] == "light":
        return
    for label, root, option in [("base", baseline, "--freeze"), ("delta", current, "--compare")]:
        for check in ("quality", "contracts"):
            extended = ["--extended"] if check == "contracts" else []
            yield (
                check + "-" + label,
                root,
                module("scripts.check_" + check, option, folder / (check + ".json"), *extended),
            )
    yield "verify", current, module("scripts.verify", "--quality")
    if "synthetic" in info["steps"]:
        yield "synthetic", current, module("pytest", "-q", "-ra", *CORE)
    if "browser" in info["steps"]:
        yield (
            "browser",
            current / "frontend",
            [
                "node",
                "node_modules/@playwright/test/cli.js",
                "test",
                "tests/workspace-locked-cut.spec.js",
                "--reporter=list",
                "--workers=1",
                "--output",
                folder / "browser",
            ],
        )


def run(base, folder):
    info = plan(base)
    ready(info)
    folder = folder.resolve()
    new_folder(folder)
    report = dict(plan=info, results=[], status="incomplete")
    try:
        heavy = info["risk"] != "light"
        with (
            snapshot(info["head"], frontend=heavy, parent=folder) as current,
            snapshot(info["base"], frontend=heavy, parent=folder) as baseline,
        ):
            for name, cwd, command in checks(info, folder, current, baseline):
                result = execute(name, command, cwd, folder)
                report["results"].append(result)
                print(name, result["status"], flush=True)
                if result["status"] != "passed":
                    raise SystemExit(f"Blocked, see {folder / result['log']}")
        if [r["name"] for r in report["results"]] != info["steps"] or plan(base) != info:
            raise ValueError("Incomplete checks or changed source")
        report["status"] = "passed"
    finally:
        with (folder / "run.json").open("x", encoding="utf8") as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "run"))
    parser.add_argument("--base", default="main")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.action == "plan":
        print(json.dumps(plan(args.base), ensure_ascii=False, indent=2))
    elif not args.out:
        parser.error("run requires a new --out directory")
    else:
        run(args.base, args.out)


if __name__ == "__main__":
    main()
