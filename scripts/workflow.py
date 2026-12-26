"""Plan from Git, then run offline checks on disposable snapshots of committed code."""

from __future__ import annotations

import argparse
from collections import Counter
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
from xml.etree import ElementTree

from scripts.check_contracts import _browser_cases
from scripts.verify import QUICK

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable
GUIDES = {
    "README.md",
    "AGENTS.md",
    *(f"docs/{name}.md" for name in ("DEVELOPMENT", "DEPLOYMENT", "ARCHITECTURE", "BUSINESS_RULES")),
}
BROWSER_SPEC = "tests/workspace-locked-cut.spec.js"
FROZEN = {"quality-base": "quality.json", "contracts-base": "contracts.json"}
NONPASS = re.compile(
    r"\b[1-9]\d* (?:skipped|xfailed|xpassed|flaky|did not run)\b|"
    r"(?:#|ℹ) (?:skipped|todo) [1-9]|# (?:SKIP|TODO)\b"
)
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


def execute(name, command, cwd, folder, timeout=900, *, listing=False):
    log = folder / (name + ".log")
    start = monotonic()
    code = None
    with log.open("xb") as file, TemporaryDirectory(dir=folder, prefix="tmp-") as temp:
        env = dict(offline(), TEMP=temp, TMP=temp, TMPDIR=temp)
        if name == "browser":
            env["PLAYWRIGHT_JSON_OUTPUT_FILE"] = str(folder / "browser.json")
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
    if status == "passed" and not listing:
        if NONPASS.search(body):
            status = "skipped"
        elif command[1:3] == ["-m", "pytest"] and not re.search(r"\b[1-9]\d* passed\b", body):
            status = "failed"
    return dict(
        name=name,
        command=list(map(str, command)),
        status=status,
        exit=code,
        seconds=round(monotonic() - start, 2),
        log=log.name,
        sha256=digest(log),
    )


def pytest_command(folder, name, *cases):
    return [
        PY, "-m", "pytest", "-q", "-ra", *cases,
        "-p", "scripts.pytest_evidence", "--junitxml", folder / (name + ".xml"),
    ]


def commands(info, folder, workflow_cases):
    if not workflow_cases:
        raise ValueError("Missing workflow regression tests")
    result = {
        "guides": pytest_command(folder, "guides", "tests/engineering/test_quality_gates.py"),
        "boundaries": pytest_command(folder, "boundaries", "tests/engineering/test_dependency_directions.py"),
        "workflow": pytest_command(folder, "workflow", *workflow_cases),
    }
    for label, option in (("base", "--freeze"), ("delta", "--compare")):
        for check in ("quality", "contracts"):
            result[check + "-" + label] = [
                PY, "-m", "scripts.check_" + check, option, folder / (check + ".json"),
                *(["--extended"] if check == "contracts" else []),
            ]
    result["verify"] = [PY, "-m", "scripts.verify", "--quality", "--junitxml", folder / "verify.xml"]
    result["synthetic"] = pytest_command(folder, "synthetic", *CORE)
    result["browser"] = [
        "node", "node_modules/@playwright/test/cli.js", "test", BROWSER_SPEC,
        "--reporter=list,json", "--workers=1", "--output", folder / "browser",
    ]
    return {name: result[name] for name in info["steps"]}


def tree_paths(info):
    return git("ls-tree", "-r", "--name-only", "-z", info["head"]).split("\0")


def checks(info, folder, current, baseline):
    paths = tree_paths(info)
    cases = sorted(p for p in paths if re.fullmatch(r"tests/engineering/test_workflow_[^/]+\.py", p))
    for name, command in commands(info, folder, cases).items():
        root = baseline if name.endswith("-base") else current
        yield name, root / "frontend" if name == "browser" else root, command


def quick_cases(paths):
    cases = [path for path in paths if Path(path).stem in QUICK and path.startswith("tests/")]
    require(len(cases) == len(QUICK), "Missing quick test files")
    return sorted(cases)


def pytest_targets(name, command, quick):
    if command[1:3] == ["-m", "pytest"]:
        return command[5:-4]
    return quick if name == "verify" else []


def listing_command(name, command, quick):
    targets = pytest_targets(name, command, quick)
    if targets:
        return [PY, "-m", "pytest", "-q", "--collect-only", *targets]
    if name == "browser":
        return [*command[:4], "--list", "--reporter=json"]
    return None


def execute_checked(name, command, cwd, folder, quick=()):
    listing = listing_command(name, command, quick)
    inventory = None
    if listing:
        inventory = execute(name + "-cases", listing, cwd, folder, listing=True)
        require(inventory["status"] == "passed", "Blocked at " + inventory["name"])
    result = execute(name, command, cwd, folder)
    if inventory:
        result["collection"] = inventory
    return result


def collected_log(folder, item, command, quick=()):
    listing = listing_command(item["name"], command, quick)
    collection = item.get("collection", {})
    require(collection.get("name") == item["name"] + "-cases", "Missing collected test cases")
    return passed_log(folder, collection, listing, listing=True)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def matches_command(actual, expected):
    if not isinstance(actual, list) or not actual or not isinstance(actual[0], str):
        return False
    program = Path(actual[0]).name.lower()
    if expected[0] == PY:
        return bool(re.fullmatch(r"python(?:3(?:\.12)?)?(?:\.exe)?", program)) and actual[1:] == list(map(str, expected[1:]))
    return actual == list(map(str, expected))


def passed_log(folder, item, expected, *, listing=False):
    name = item["name"]
    log = folder / (name + ".log")
    require(
        item["status"] == "passed"
        and type(item["exit"]) is int
        and item["exit"] == 0
        and item["log"] == log.name
        and matches_command(item.get("command"), expected)
        and log.is_file()
        and digest(log) == item["sha256"],
        "Invalid evidence for " + log.name,
    )
    body = log.read_text(encoding="utf8", errors="replace")
    require(body.strip() and (listing or not NONPASS.search(body)), "Invalid output for " + name)
    return body


def pytest_collection(body, targets):
    cases = [line for line in body.splitlines() if "::" in line and line.startswith("tests/")]
    counts = re.findall(r"\b([1-9]\d*) tests? collected\b", body)
    require(
        cases and len(cases) == len(set(cases)) and counts and int(counts[-1]) == len(cases),
        "Missing or incomplete pytest collection",
    )
    for target in targets:
        require(
            any(case == target or case.startswith((target + "::", target + "[")) for case in cases),
            "Missing collected pytest target: " + target,
        )
    return cases


def pytest_proof(report, body, expected):
    try:
        suite, = ElementTree.parse(report).getroot().findall("testsuite")
        cases = suite.findall("testcase")
        observed = []
        for case in cases:
            property_node, = case.findall("./properties/property[@name='markush_nodeid']")
            observed.append(property_node.attrib["value"])
        summaries = re.findall(r"\b([1-9]\d*) passed\b", body)
        valid = (
            cases and len(cases) == len(set(observed)) == int(suite.attrib["tests"])
            and summaries and int(summaries[-1]) == len(cases)
            and all(suite.attrib[k] == "0" for k in ("errors", "failures", "skipped"))
            and all(not any(c.find(k) is not None for k in ("failure", "error", "skipped")) for c in cases)
        )
        require(valid, "No complete passing pytest execution in " + report.name)
        require(sorted(observed) == sorted(expected), "Pytest execution differs from collection in " + report.name)
    except (OSError, ElementTree.ParseError, KeyError) as exc:
        raise ValueError("Invalid pytest report " + report.name) from exc


def browser_proof(folder, body, expected):
    report = json.loads((folder / "browser.json").read_text(encoding="utf8"))
    stats = report["stats"]
    cases = []

    def collect(suite, parents=()):
        titles = (*parents, suite["title"]) if parents else (suite["file"].replace("\\", "/"),)
        for spec in suite.get("specs", []):
            for test in spec["tests"]:
                case = (*titles, spec["title"], test["projectName"], test["expectedStatus"])
                cases.append(" › ".join(case))
                require(
                    test["status"] == "expected" and test["expectedStatus"] == "passed"
                    and [result["status"] for result in test["results"]] == ["passed"],
                    "Browser case did not execute successfully",
                )
        for child in suite.get("suites", []):
            collect(child, titles)

    for suite in report["suites"]:
        collect(suite)
    require(
        cases and sorted(cases) == sorted(expected) and not report["errors"]
        and stats["expected"] == len(cases)
        and all(stats[key] == 0 for key in ("skipped", "unexpected", "flaky"))
        and re.search(rf"\b{len(cases)} passed\b", body),
        "Incomplete browser execution",
    )


def evidence_files(info):
    steps = info["steps"]
    return [
        *(FROZEN[name] for name in steps if name in FROZEN),
        *(name + ".xml" for name in steps if name in {"guides", "boundaries", "workflow", "verify", "synthetic"}),
        *(["browser.json"] if "browser" in steps else []),
    ]


def verify_evidence(folder, info, report):
    require([r["name"] for r in report["results"]] == info["steps"], "Missing mandatory step")
    paths = tree_paths(info)
    cases = sorted(p for p in paths if re.fullmatch(r"tests/engineering/test_workflow_[^/]+\.py", p))
    expected = commands(info, folder, cases)
    quick = quick_cases(paths) if "verify" in expected else []
    originals = report.get("files", {})
    names = evidence_files(info)
    require(
        set(originals) == set(names)
        and all((folder / name).is_file() and digest(folder / name) == originals[name] for name in names),
        "Missing or modified test evidence",
    )
    for item in report["results"]:
        name = item["name"]
        command = expected[name]
        body = passed_log(folder, item, command)
        targets = pytest_targets(name, command, quick)
        if targets:
            collection = collected_log(folder, item, command, quick)
            cases = pytest_collection(collection, targets)
            pytest_proof(folder / (name + ".xml"), body, cases)
        if name == "verify":
            totals = re.findall(r"^# tests ([1-9]\d*)\s*$", body, re.MULTILINE)
            node_cases = re.findall(r"^ok \d+ - (.+)$", body, re.MULTILINE)
            required_node = json.loads((folder / "contracts.json").read_text(encoding="utf8"))["node"]
            require(
                len(totals) == 1
                and len(node_cases) >= int(totals[0])
                and not (Counter(required_node) - Counter(node_cases))
                and re.search(rf"^# pass {totals[0]}\s*$", body, re.MULTILINE)
                and re.search(r"^# fail 0\s*$", body, re.MULTILINE),
                "Incomplete Node execution",
            )
        elif name == "browser":
            collection = collected_log(folder, item, command)
            browser_proof(folder, body, _browser_cases(json.loads(collection)["suites"]))


def run(base, folder):
    info = plan(base)
    ready(info)
    folder = folder.resolve()
    new_folder(folder)
    report = dict(plan=info, results=[], files={}, status="incomplete")
    try:
        heavy = info["risk"] != "light"
        with (
            snapshot(info["head"], frontend=heavy, parent=folder) as current,
            snapshot(info["base"], frontend=heavy, parent=folder) as baseline,
        ):
            quick = quick_cases(tree_paths(info)) if "verify" in info["steps"] else []
            for name, cwd, command in checks(info, folder, current, baseline):
                result = execute_checked(name, command, cwd, folder, quick)
                report["results"].append(result)
                print(name, result["status"], flush=True)
                if result["status"] != "passed":
                    raise SystemExit(f"Blocked, see {folder / result['log']}")
                for file in evidence_files({"steps": [name]}):
                    report["files"][file] = digest(folder / file)
        verify_evidence(folder, info, report)
        if plan(base) != info:
            raise ValueError("Source changed during checks")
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
