"""Build and rehearse locally. No deploy, merge, network, or production directory argument."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from scripts import policy, reviews, update_program, workflow
from scripts.reviews import require

ARTIFACTS = ("baseline.zip", "candidate.zip")
STEPS = (
    "build-baseline",
    "package-baseline",
    "build-candidate",
    "package-candidate",
    "smoke-old",
    "smoke-new",
    "smoke-restored",
    "recovery",
)
SMOKE = """
from pathlib import Path
import sys
sys.path.insert(0,str(Path.cwd()))
from fastapi.testclient import TestClient
from markush import app
assert Path(app.__file__).resolve().is_relative_to(Path.cwd())
api=app.create_app(data_dir=Path(sys.argv[1]), run_worker=False)
with TestClient(api) as client:
    assert client.get('/api/health').json()['status']=='ok'
    assert client.get('/api/me').status_code==401
    assert client.get('/').content==(Path('frontend/dist/index.html')).read_bytes()
print("Local import, health, anonymous denial and index passed")
"""


def inventory(root):
    return {
        file.relative_to(root).as_posix(): update_program.digest(file)
        for file in root.rglob("*")
        if file.is_file()
    }


def exercise(installed, payload, backup, smoke):
    before = inventory(installed)
    old = update_program.check_payload(installed)
    new = update_program.check_payload(payload)
    smoke("smoke-old", installed)
    update_program.upgrade(payload, installed, backup)
    try:
        require(update_program.check_payload(installed) == new, "Wrong upgraded content")
        smoke("smoke-new", installed)
    finally:
        update_program.rollback(installed, backup)
    require(inventory(installed) == before, "Rollback did not restore exact file set")
    smoke("smoke-restored", installed)
    require(inventory(installed) == before, "Startup altered restored program")
    return dict(
        before=len(old),
        after=len(new),
        restored=len(before),
        original=reviews.identity(before),
        rollback=reviews.identity(inventory(installed)),
    )


def receipt(folder, info):
    files = [*ARTIFACTS, *(name + ".log" for name in STEPS)]
    return dict(
        status="rehearsed",
        head=info["head"],
        base=info["base"],
        tree=info["tree"],
        hashes={name: update_program.digest(folder / name) for name in files},
    )


def check(folder, info, record):
    require(record == receipt(folder, info), "Invalid release evidence, changed archive or stale candidate")


def rehearse(folder, assets):
    info = workflow.plan("main")
    policy.history(info, workflow.git("branch", "--show-current"))
    workflow.new_folder(folder)
    result = {"status": "incomplete", "head": info["head"], "steps": []}

    def step(name, cmd, cwd):
        record = workflow.execute(name, cmd, cwd, folder)
        result["steps"].append(record)
        print(name, record["status"], flush=True)
        require(record["status"] == "passed", "Blocked at " + name)

    try:
        expected_hashes = {}
        npm = shutil.which("npm") or "npm"
        with TemporaryDirectory(dir=folder, prefix="lab-") as tmp:
            lab = Path(tmp)
            for name, sha in (("baseline", info["base"]), ("candidate", info["head"])):
                with workflow.snapshot(sha, frontend=True, parent=folder) as root:
                    source = assets / "ocr-runtime"
                    require(
                        source.is_dir() and not source.is_symlink() and not source.is_junction(),
                        "Missing trusted offline OCR assets",
                    )
                    shutil.copytree(source, root / "dist/ocr-runtime", symlinks=True)
                    step("build-" + name, [npm, "run", "build"], root / "frontend")
                    archive = folder / (name + ".zip")
                    step(
                        "package-" + name,
                        [
                            workflow.PY,
                            "-m",
                            "scripts.package_update",
                            archive,
                            "--xlsx-wheels",
                            assets / "xlsx-wheels",
                        ],
                        root,
                    )
                    expected = archive.with_suffix(".sha256").read_text(encoding="ascii").split()[0]
                    require(expected == update_program.digest(archive), "Package digest mismatch")
                    expected_hashes[archive.name] = expected
                    with ZipFile(archive) as bundle:
                        bundle.extractall(lab / name)
            installed = lab / "baseline/app"
            (installed / "local-note.txt").write_text("synthetic local file", encoding="utf8")

            def smoke(label, root):
                step(label, [workflow.PY, "-I", "-B", "-c", SMOKE, lab / "synthetic-data"], root)

            result["transition"] = exercise(installed, lab / "candidate/app", lab / "backup", smoke)
            with workflow.snapshot(info["head"], frontend=False, parent=folder) as test_root:
                step(
                    "recovery",
                    [
                        workflow.PY,
                        "-m",
                        "pytest",
                        "-q",
                        "-ra",
                        "tests/projects/test_workspace_recovery.py",
                        "tests/engineering/test_update_program.py",
                    ],
                    test_root,
                )
        require(workflow.plan("main") == info, "Source changed during rehearsal")
        result["receipt"] = receipt(folder, info)
        require(
            all(result["receipt"]["hashes"][k] == v for k, v in expected_hashes.items()),
            "An archive changed during the rehearsal",
        )
        result["status"] = "passed"
    finally:
        save(folder / "rehearsal.json", result)


def save(path, data):
    with path.open("x", encoding="utf8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)


def accept(run, review, folder):
    info = workflow.plan("main")
    gate = policy.local_gate(info, workflow.git("branch", "--show-current"), run, review)
    result = reviews.read(folder / "rehearsal.json")
    require(result["status"] == "passed" and result["head"] == info["head"], "Incomplete rehearsal")
    require([r["name"] for r in result["steps"]] == list(STEPS), "Missing rehearsal step")
    for item in result["steps"]:
        require(
            item["status"] == "passed"
            and item["exit"] == 0
            and item["sha256"] == result["receipt"]["hashes"][item["name"] + ".log"],
            "Invalid step",
        )
    transition = result["transition"]
    require(transition["original"] == transition["rollback"], "Failed rollback")
    check(folder, info, result["receipt"])
    require(info == workflow.plan("main"), "Source changed during acceptance")
    return dict(
        technical="passed",
        head=info["head"],
        tree=info["tree"],
        base=info["base"],
        gate=gate,
        artifacts=result["receipt"]["hashes"],
        transition=transition,
        business="unconfirmed",
        merge="not performed",
        deployment="not performed",
        rollback="temporary copy only",
        production="unverified",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    build = commands.add_parser("rehearse")
    build.add_argument("--assets", type=Path, required=True)
    build.add_argument("--out", type=Path, required=True)
    for action in ("accept", "check"):
        sub = commands.add_parser(action)
        for key in ("run", "review", "rehearsal"):
            sub.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args()
    if args.action == "rehearse":
        rehearse(args.out.resolve(), args.assets.resolve())
        return
    evidence = accept(args.run, args.review, args.rehearsal)
    path = args.rehearsal / "acceptance.json"
    if args.action == "accept":
        save(path, evidence)
    else:
        require(reviews.read(path) == evidence, "Acceptance record changed")
    print(json.dumps(evidence, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
