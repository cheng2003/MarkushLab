"""Local Git conventions and offline PR checks. Does not contact GitHub."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

from scripts import reviews, workflow
from scripts.reviews import require

TYPES = r"(?:feat|fix|refactor|perf|test|docs|chore|ci|build|dev)"
HOOKS = ROOT / ".githooks"
SECTIONS = ("验收条件", "证据", "独立评审", "风险与回退")


def conventions(branch, subjects, body=None):
    require(re.fullmatch(TYPES + r"/[a-z0-9][a-z0-9-]*", branch), "Use a task branch like fix/import-id")
    require(subjects, "No commits")
    for title in subjects:
        require(re.fullmatch(TYPES + r"\([a-z0-9_-]+\): \S.*", title), "Expected type(scope): summary")
    if body is not None:
        body = re.sub(r"<!--.*?-->", "", body, flags=re.S)
        parts = re.split(r"(?m)^##[ \t]+", body)
        sections = [part.strip().partition("\n") for part in parts[1:]]
        require(
            tuple(name.strip() for name, _, _ in sections) == SECTIONS
            and all(value.strip() for _, _, value in sections),
            "Complete all four PR sections",
        )


def install(root):
    def local(*args):
        return subprocess.run(
            ["git", *args], cwd=root, capture_output=True, text=True, encoding="utf8", check=True
        ).stdout.strip()

    root = root.resolve()
    require(Path(local("rev-parse", "--show-toplevel")).resolve() == root, "Use a worktree root")
    hooks = Path(local("rev-parse", "--path-format=absolute", "--git-path", "hooks")).resolve()
    require(
        all(
            (HOOKS / name).is_file() and (HOOKS / name).stat().st_size and not (HOOKS / name).is_symlink()
            for name in ("pre-commit", "commit-msg", "pre-push", "reference-transaction")
        ),
        "Missing versioned hooks",
    )
    enabled = subprocess.run(
        ["git", "config", "--bool", "--get", "extensions.worktreeConfig"],
        cwd=root,
        capture_output=True,
        check=False,
    )
    require(enabled.stdout.strip() == b"true", "Enable per-worktree configuration before installing")
    if hooks == HOOKS:
        return
    common = Path(local("rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()
    require(
        hooks == common / "hooks" and not any(p for p in hooks.glob("*") if not p.name.endswith(".sample")),
        "Existing hooks must be preserved",
    )
    local("config", "--worktree", "core.hooksPath", HOOKS.as_posix())


def history(info, branch, body=None):
    workflow.ready(info)
    titles = workflow.git("log", "--format=%s", info["base"] + ".." + info["head"]).splitlines()
    conventions(branch, titles, body)
    changes = workflow.git(
        "log",
        "--pretty=format:",
        "--name-only",
        "-z",
        "-m",
        "--no-renames",
        info["base"] + ".." + info["head"],
    )
    for path in changes.casefold().split("\0"):
        parts = path.split("/")
        require(
            not (
                {"datasets", "instance"} & set(parts)
                or parts[-1].startswith(".env")
                or path.endswith((".clixml", ".sqlite3", ".pem", ".key"))
            ),
            "Private path found in candidate history",
        )


def verified_run(folder, plan):
    report = reviews.read(folder / "run.json")
    require(report["status"] == "passed" and report["plan"] == plan, "Unsuccessful or stale run")
    require([item["name"] for item in report["results"]] == plan["steps"], "Missing mandatory step")
    for item in report["results"]:
        name = item["name"] + ".log"
        require(
            item["status"] == "passed"
            and type(item["exit"]) is int
            and item["exit"] == 0
            and item["log"] == name
            and workflow.digest(folder / name) == item["sha256"],
            "Invalid evidence for " + name,
        )
    return workflow.digest(folder / "run.json")


def local_gate(info, branch, run, review):
    history(info, branch)
    proof = verified_run(run, info)
    decision = reviews.inspect(review, info)
    require(decision["passed"], "Independent review blocked")
    return dict(run=proof, review=decision)


def check_push(remote, url, lines, branch, expected):
    ref = "refs/heads/" + branch
    require(
        remote == "origin" and url and url == os.getenv("MARKUSH_APPROVED_URL"), "Unapproved push destination"
    )
    require(len(lines) == 1, "One approved task branch per push")
    source, head, dest, old = lines[0].split()
    require(
        source == dest == ref and head == expected == os.getenv("MARKUSH_APPROVED_PUSH"),
        "Explicit approval for this task branch and SHA required",
    )
    require(re.fullmatch(r"[0-9a-f]{40}", old), "Unknown prior commit")
    if old != "0" * 40:
        workflow.git("merge-base", "--is-ancestor", old, head)


def push():
    branch = workflow.git("branch", "--show-current")
    info = workflow.plan("main")
    require(len(sys.argv) == 4, "Expected Git pre-push arguments")
    check_push(sys.argv[2], sys.argv[3], sys.stdin.read().splitlines(), branch, info["head"])
    local_gate(info, branch, Path(os.environ["MARKUSH_CHECK_RUN"]), Path(os.environ["MARKUSH_CHECK_REVIEW"]))


def main():
    if sys.argv[1:2] == ["push"]:
        workflow.ROOT = Path.cwd().resolve()
        push()
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "ci", "message"))
    parser.add_argument("path", nargs="?", type=Path)
    parser.add_argument("--base", default="main")
    args = parser.parse_args()
    if args.action == "message":
        # Shared hook sources may be in another checkout. Inspect the caller's worktree.
        workflow.ROOT = Path.cwd().resolve()
    if args.action == "install":
        install(args.path or Path.cwd())
    elif args.action == "message":
        conventions(
            workflow.git("branch", "--show-current"),
            [args.path.read_text(encoding="utf-8-sig").splitlines()[0]],
        )
    else:
        info = workflow.plan(args.base)
        require(info["head"] == os.environ["CANDIDATE_SHA"], "Wrong checkout")
        history(
            info,
            os.environ["TASK_BRANCH"],
            None if os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch" else os.environ["PR_BODY"],
        )


if __name__ == "__main__":
    main()
