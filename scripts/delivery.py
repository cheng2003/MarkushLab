"""Build and rehearse locally. No deploy, merge, network, or production directory argument."""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import re
import shutil
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from scripts import package_update, policy, reviews, update_program, workflow
from scripts.package_sources import checked_path, source_file
from scripts.reviews import require

ARTIFACTS = ("baseline.zip", "candidate.zip", "baseline.sha256", "candidate.sha256")
STEPS = (
    "build-baseline",
    "package-baseline",
    "build-candidate",
    "package-candidate",
    "smoke-old",
    "preflight",
    "upgrade",
    "smoke-new",
    "rollback",
    "smoke-restored",
    "legacy-preflight",
    "legacy-upgrade",
    "legacy-rollback",
    "recovery",
)
RECOVERY_CASES = (
    "tests/projects/test_workspace_recovery.py",
    "tests/engineering/test_update_program.py",
)
SMOKE = """
from pathlib import Path, PurePosixPath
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


def exercise(installed, payload, backup, smoke, invoke):
    before = inventory(installed)
    new, obsolete = update_program.check_upgrade(
        payload, installed, legacy_registry=payload.parent / "legacy_modules.json"
    )
    expected = {**{name: value for name, value in before.items() if name not in obsolete}, **new}
    smoke("smoke-old", installed)
    invoke("preflight", installed, backup)
    invoke("upgrade", installed, backup)
    try:
        upgraded = inventory(installed)
        require(upgraded == expected, "Wrong upgraded content")
        smoke("smoke-new", installed)
    finally:
        invoke("rollback", installed, backup)
    restored = inventory(installed)
    require(restored == before, "Rollback did not restore exact file set")
    smoke("smoke-restored", installed)
    require(inventory(installed) == restored, "Startup altered restored program")
    return dict(original=before, upgraded=upgraded, restored=restored)


def bundle_command(action, bundle, installed, backup):
    if action == "preflight":
        return [
            "powershell.exe", "-NoProfile", "-NonInteractive", "-File", bundle / "update.ps1",
            "-CheckOnly", "-Target", installed, "-CheckPython", workflow.PY,
        ]
    paths = [bundle / "app", installed, backup] if action == "upgrade" else [installed, backup]
    return [workflow.PY, "-I", "-B", bundle / "update_program.py", action, *paths]


def check_bundle_log(body, expected):
    require(json.loads(body) == expected, "Extracted preflight disagrees with bundle files")


def extract_archive(archive, destination):
    with ZipFile(archive) as bundle:
        members = bundle.namelist()
        require(len({name.casefold() for name in members}) == len(members), "Duplicate bundle path")
        for name in members:
            path = PurePosixPath(name)
            require(
                path.as_posix() == name and not path.is_absolute()
                and all(part != ".." and part.rstrip(" .") == part for part in path.parts)
                and ":" not in name and "\\" not in name,
                "Invalid update bundle path",
            )
        bundle.extractall(destination)


def archive_hashes(archive):
    expected = update_program.digest(archive)
    sidecar = archive.with_suffix(".sha256")
    data = sidecar.read_bytes()
    require(data.decode("ascii").split() == [expected, archive.name], "Package digest mismatch")
    return {archive.name: expected, sidecar.name: sha256(data).hexdigest()}


def archive_digest(archive):
    return archive_hashes(archive)[archive.name]


def receipt(folder, info):
    files = [
        *(name + ".log" for name in STEPS),
        "recovery-cases.log", "recovery.xml", "program-inventories.json",
    ]
    return dict(
        status="rehearsed",
        head=info["head"],
        base=info["base"],
        tree=info["tree"],
        hashes={
            **{name: update_program.digest(folder / name) for name in files},
            **archive_hashes(folder / "baseline.zip"),
            **archive_hashes(folder / "candidate.zip"),
        },
    )


def check(folder, info, record):
    require(record == receipt(folder, info), "Invalid release evidence, changed archive or stale candidate")


def stage_inputs(root, assets, modules):
    require(not assets.is_symlink() and not assets.is_junction(), "Unexpected link in offline assets")
    checked_path(assets, "xlsx-wheels")
    ocr = checked_path(assets, "ocr-runtime")
    names = set(package_update.OCR_REQUIRED) | {p.name for p in ocr.glob("*.dll")}
    for name in sorted(names):
        file = source_file(assets, "ocr-runtime/" + name)
        dest = root / "dist/ocr-runtime" / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(file, dest)

    # Vite resolves junctions to external paths. Packaging needs local module IDs.
    def reject_links(directory, names):
        for name in names:
            path = Path(directory) / name
            require(not path.is_symlink() and not path.is_junction(), "Unexpected dependency link")
        return {".vite", ".vite-temp", ".cache"}

    require(not modules.is_symlink() and not modules.is_junction(), "Unexpected node_modules link")
    shutil.copytree(modules, root / "frontend/node_modules", ignore=reject_links)


def rehearsal_commands(folder, lab):
    npm = shutil.which("npm") or "npm"
    commands = {"build-" + name: [npm, "run", "build"] for name in ("baseline", "candidate")}
    # The approved asset path does not survive cleanup of rehearsal snapshots.
    for name in ("baseline", "candidate"):
        commands["package-" + name] = [
            workflow.PY, "-m", "scripts.package_update", folder / (name + ".zip"),
            "--xlsx-wheels",
        ]
    for name in ("smoke-old", "smoke-new", "smoke-restored"):
        commands[name] = [workflow.PY, "-I", "-B", "-c", SMOKE, lab / "synthetic-data"]
    for prefix, installed in (("", lab / "baseline/app"), ("legacy-", lab / "legacy")):
        for action in ("preflight", "upgrade", "rollback"):
            commands[prefix + action] = bundle_command(
                action, lab / "candidate", installed, lab / (prefix + "backup")
            )
    commands["recovery"] = workflow.pytest_command(folder, "recovery", *RECOVERY_CASES)
    return commands


def rehearse(folder, assets):
    info = workflow.plan("main")
    policy.history(info, workflow.git("branch", "--show-current"))
    workflow.new_folder(folder)
    result = {"status": "incomplete", "head": info["head"], "steps": []}

    def step(name, cmd, cwd):
        record = workflow.execute_checked(name, cmd, cwd, folder)
        result["steps"].append(record)
        print(name, record["status"], flush=True)
        require(record["status"] == "passed", "Blocked at " + name)

    try:
        expected_hashes = {}
        with TemporaryDirectory(dir=folder, prefix="lab-") as tmp:
            lab = Path(tmp)
            result["lab"] = lab.name
            result["wheel_source"] = str(assets / "xlsx-wheels")
            commands = rehearsal_commands(folder, lab)
            for name, sha in (("baseline", info["base"]), ("candidate", info["head"])):
                with workflow.snapshot(sha, frontend=False, parent=folder) as root:
                    stage_inputs(root, assets, workflow.ROOT / "frontend/node_modules")
                    step("build-" + name, commands["build-" + name], root / "frontend")
                    archive = folder / (name + ".zip")
                    step("package-" + name, [*commands["package-" + name], assets / "xlsx-wheels"], root)
                    expected_hashes.update(archive_hashes(archive))
                    extract_archive(archive, lab / name)
            installed = lab / "baseline/app"
            legacy = lab / "legacy"
            for name in ("markush/app.py", "frontend/dist/index.html"):
                update_program.copy(installed / name, legacy / name)
            for root in (installed, legacy):
                (root / "local-note.txt").write_text("synthetic local file", encoding="utf8")
            bundle = lab / "candidate"
            expected = update_program.check_bundle(bundle)

            def smoke(label, root):
                step(label, commands[label], root)

            def invoke(action, target, backup):
                label = ("legacy-" if target == legacy else "") + action
                step(label, bundle_command(action, bundle, target, backup), lab)
                if action == "preflight":
                    check_bundle_log((folder / (label + ".log")).read_text(encoding="utf8"), expected)

            current = exercise(installed, bundle / "app", lab / "backup", smoke, invoke)
            historic = exercise(legacy, bundle / "app", lab / "legacy-backup", lambda *_: None, invoke)
            save(folder / "program-inventories.json", dict(current=current, legacy=historic))
            candidate_files = update_program.check_payload(bundle / "app")
            result["transition"] = summarize_inventory(current, candidate_files)
            result["legacy_transition"] = summarize_inventory(historic, candidate_files)
            with workflow.snapshot(info["head"], frontend=False, parent=folder) as test_root:
                step("recovery", commands["recovery"], test_root)
        require(workflow.plan("main") == info, "Source changed during rehearsal")
        result["receipt"] = receipt(folder, info)
        require(
            all(result["receipt"]["hashes"][k] == v for k, v in expected_hashes.items()),
            "An archive changed during the rehearsal",
        )
        validate(result, folder)
        result["status"] = "passed"
    finally:
        save(folder / "rehearsal.json", result)


def save(path, data):
    with path.open("x", encoding="utf8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)


def validate(result, folder):
    require([r["name"] for r in result["steps"]] == list(STEPS), "Missing rehearsal step")
    require(re.fullmatch(r"lab-[a-z0-9_]+", result["lab"]), "Invalid rehearsal directory")
    assets = Path(result["wheel_source"])
    require(assets.is_absolute() and assets.name == "xlsx-wheels", "Invalid rehearsal asset directory")
    commands = rehearsal_commands(folder, folder / result["lab"])
    for package in ("package-baseline", "package-candidate"):
        commands[package].append(assets)
    bodies = {}
    for item in result["steps"]:
        name = item["name"]
        bodies[name] = workflow.passed_log(folder, item, commands[name])
        require(item["sha256"] == result["receipt"]["hashes"][name + ".log"], "Changed rehearsal step")
    recovery = result["steps"][-1]
    collection = workflow.collected_log(folder, recovery, commands["recovery"])
    cases = workflow.pytest_collection(collection, RECOVERY_CASES)
    workflow.pytest_proof(folder / "recovery.xml", bodies["recovery"], cases)
    for name in ("baseline", "candidate"):
        archive_digest(folder / (name + ".zip"))
    with TemporaryDirectory(dir=folder, prefix="inspect-") as tmp:
        root = Path(tmp) / "candidate"
        extract_archive(folder / "candidate.zip", root)
        proof = update_program.check_bundle(root)
        candidate_files = update_program.check_payload(root / "app")
    for name in ("preflight", "legacy-preflight"):
        check_bundle_log(bodies[name], proof)
    inventories = reviews.read(folder / "program-inventories.json")
    validate_inventories(result, inventories, candidate_files)


def summarize_inventory(proof, candidate_files):
    original, upgraded, restored = (proof[key] for key in ("original", "upgraded", "restored"))
    require(
        original == restored and "local-note.txt" in original
        and upgraded.get("local-note.txt") == original["local-note.txt"]
        and all(upgraded.get(name) == value for name, value in candidate_files.items()),
        "Invalid program inventory evidence",
    )
    return dict(
        before=len(original) - 1,
        after=len(candidate_files),
        restored=len(restored),
        original=reviews.identity(original),
        rollback=reviews.identity(restored),
    )


def validate_inventories(result, inventories, candidate_files):
    for key, label in (("transition", "current"), ("legacy_transition", "legacy")):
        summary = result[key]
        validate_transition(summary)
        require(summary == summarize_inventory(inventories[label], candidate_files), "Changed rollback summary")


def validate_transition(t):
    require(
        all(type(t[k]) is int and t[k] > 0 for k in ("before", "after", "restored"))
        and t["restored"] == t["before"] + 1
        and isinstance(t["original"], str)
        and re.fullmatch("[a-f0-9]{64}", t["original"])
        and t["original"] == t["rollback"],
        "Invalid rollback proof",
    )


def accept(run, review, folder):
    info = workflow.plan("main")
    gate = policy.local_gate(info, workflow.git("branch", "--show-current"), run, review)
    result = reviews.read(folder / "rehearsal.json")
    require(result["status"] == "passed" and result["head"] == info["head"], "Incomplete rehearsal")
    folder = folder.resolve()
    check(folder, info, result["receipt"])
    validate(result, folder)
    transition = result["transition"]
    require(info == workflow.plan("main"), "Source changed during acceptance")
    return dict(
        technical="passed",
        rehearsal=update_program.digest(folder / "rehearsal.json"),
        head=info["head"],
        tree=info["tree"],
        base=info["base"],
        gate=gate,
        artifacts=result["receipt"]["hashes"],
        transition=transition,
        legacy_transition=result["legacy_transition"],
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
        rehearse(args.out.resolve(), args.assets.absolute())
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
