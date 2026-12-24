"""Verify an extracted runtime and upgrade only identified program files.

Standalone standard-library helper for the Windows installers. User data, the
virtual environment and application credentials never belong to this manifest.
"""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil

MANIFEST = "runtime-files.json"
ROOT_FILES = {"README.md", "SPEC.md", "UPDATE.md", "requirements.txt", "requirements-dev.txt",
              "requirements-xlsx.txt", "DEPLOY.md"}
ALLOWED = ("markush/", "frontend/dist/", "scripts/", "docs/", "dist/ocr-runtime/",
           "integrations/codebuddy-stage1/", "integrations/workbuddy/markush-review/")


def checked(root, name):
    parts = PurePosixPath(name).parts
    if (not parts or "/".join(parts) != name or name.startswith("/") or "\\" in name or ":" in name
            or any(part == ".." or part.endswith((" ", ".")) for part in parts)
            or not (name == MANIFEST or name in ROOT_FILES or name.startswith(ALLOWED))):
        raise ValueError(f"Invalid runtime path: {name}")
    path = root
    for part in parts:
        path = path / part
        if path.is_symlink() or path.is_junction():
            raise ValueError(f"Unexpected link in installation: {name}")
    return path


def digest(file):
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify(folder):
    manifest = checked(folder, MANIFEST)
    files = json.loads(manifest.read_text(encoding="utf-8"))
    if not isinstance(files, dict) or not {"markush/app.py", "frontend/dist/index.html"} <= files.keys():
        raise ValueError("Invalid runtime manifest")
    if MANIFEST in files or len({name.casefold() for name in files}) != len(files):
        raise ValueError("Duplicate runtime path")
    for name, expected in files.items():
        file = checked(folder, name)
        if not file.is_file() or not re.fullmatch("[0-9a-f]{64}", expected) or digest(file) != expected:
            raise ValueError(f"Missing or modified runtime file: {name}")
    return {**files, MANIFEST: digest(manifest)}


def check_modules(folder, known):
    pending = [folder / "markush"]
    while pending:
        for file in pending.pop().iterdir():
            name = file.relative_to(folder).as_posix()
            checked(folder, name)
            if file.is_dir():
                if file.name != "__pycache__":
                    pending.append(file)
            elif file.suffix.lower() in {".py", ".pyc", ".pyd"} and name not in known:
                raise ValueError(f"Unknown old Python module: {name}. Use a clean install.")


def check_payload(payload):
    files = verify(payload)
    check_modules(payload, files)
    return files


def verified_legacy_modules(installed, new):
    """Identify relocated files from the last two pre-manifest builds only.

    Git and the Windows installer may differ in line endings. The copy kept for
    rollback always preserves the original bytes. Other code must fail closed.
    """
    registry = Path(__file__).with_name("legacy_modules.json")
    if not registry.is_file():
        return set()
    known = json.loads(registry.read_text(encoding="utf8"))
    retired = set()
    for name, hashes in known.items():
        if not re.fullmatch(r"markush/[a-z][a-z0-9_]*\.py", name) or name in new:
            continue
        if "markush/_compat/" + Path(name).name not in new:
            continue
        source = checked(installed, name)
        if source.is_file():
            data = source.read_bytes().replace(b"\r\n", b"\n")
            if hashlib.sha256(data).hexdigest() not in hashes:
                raise ValueError(f"Modified legacy module: {name}. Use a clean install.")
            retired.add(name)
    return retired


def check_upgrade(payload, installed):
    new = check_payload(payload)
    old = verify(installed) if checked(installed, MANIFEST).exists() else {}
    legacy = set() if old else verified_legacy_modules(installed, new)
    check_modules(installed, old.keys() | new.keys() | legacy)
    for name in new:
        dest = checked(installed, name)
        if dest.exists() and not dest.is_file():
            raise ValueError(f"Local file blocks update: {name}")
        if (not old and dest.exists() and name.startswith("markush/") and name.endswith(".py")
                and name.count("/") > 1 and not name.startswith("markush/stage1_api/")
                and digest(dest) != new[name]):
            raise ValueError(f"Local file blocks update: {name}")
        if dest.exists() and old and name not in old:
            allowed = {new[name]}
            # Before consolidation, setup copied this guide outside the managed
            # set. Recognize only an exact copy of the verified original.
            if name == "DEPLOY.md" and "docs/offline-deployment.md" in old:
                allowed.add(old["docs/offline-deployment.md"])
            if digest(dest) not in allowed:
                raise ValueError(f"Local file blocks update: {name}")
        if name.startswith("markush/") and name.endswith(".py"):
            conflict = (dest.parent.with_suffix(".py") if dest.name == "__init__.py"
                        else dest.with_suffix("") / "__init__.py")
            if conflict.is_file():
                raise ValueError(f"Conflicting Python module: {conflict}. Use a clean install.")
    # Retire only verified, managed implementations, built assets and superseded manuals.
    obsolete = {name for name in old.keys() - new.keys() if
                (name.startswith("markush/") and name.endswith(".py")) or name.startswith("frontend/dist/")
                or name in {"docs/stage-03.md", "docs/workspace-integration.md"}}
    return new, obsolete | legacy


def copy(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)


def restore_files(installed, backup, previous, changed):
    """Preserve any new or incomplete file separately before restoring the old version."""
    for name in reversed(changed):
        dest = checked(installed, name)
        if name in previous and dest.is_file() and digest(dest) == previous[name]:
            continue
        if dest.is_file():
            failed = checked(backup / "displaced", name)
            failed.parent.mkdir(parents=True, exist_ok=True)
            if failed.exists():
                raise ValueError(f"Refusing to overwrite retained file: {failed}")
            shutil.move(dest, failed)
        if name in previous:
            copy(checked(backup / "program", name), dest)


def upgrade(payload, installed, backup):
    new, obsolete = check_upgrade(payload, installed)
    names = sorted((new.keys() | obsolete) - {MANIFEST}) + [MANIFEST]
    (backup / "program").mkdir(parents=True, exist_ok=False)
    previous = {}
    for name in names:
        file = checked(installed, name)
        if file.is_file():
            saved = checked(backup / "program", name)
            copy(file, saved)
            previous[name] = digest(saved)
            if previous[name] != digest(file):
                raise ValueError(f"Backup verification failed: {name}")
    record = {"installed": str(installed.resolve()), "previous": previous, "new": new, "paths": names}
    (backup / "transition.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
    changed = []
    try:
        for name in names:
            dest = checked(installed, name)
            changed.append(name)
            if name in obsolete:
                retired = checked(backup / "retired", name)
                retired.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(dest, retired)
            else:
                copy(checked(payload, name), dest)
        if verify(installed) != new:
            raise ValueError("Installed files disagree with the staged program")
    except BaseException:
        restore_files(installed, backup, previous, changed)
        raise


def rollback(installed, backup):
    """Restore program files only. The operator pairs the data snapshot separately."""
    record = json.loads((backup / "transition.json").read_text(encoding="utf-8"))
    if str(installed.resolve()) != record["installed"] or verify(installed) != record["new"]:
        raise ValueError("Rollback requires the matching, unchanged installation")
    previous = record["previous"]
    names = record["paths"]
    if set(names) != previous.keys() | record["new"].keys() or len(set(names)) != len(names):
        raise ValueError("Invalid rollback inventory")
    for name, expected in previous.items():
        if digest(checked(backup / "program", name)) != expected:
            raise ValueError(f"Backup changed: {name}")
        if name not in record["new"] and checked(installed, name).exists():
            raise ValueError(f"Local file blocks rollback: {name}")
    if (backup / "displaced").exists():
        raise ValueError("Rollback already attempted. Inspect the retained program copies.")
    restore_files(installed, backup, previous, names)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("verify", "check", "upgrade", "rollback"))
    parser.add_argument("paths", type=Path, nargs="+")
    args = parser.parse_args()
    actions = {"verify": check_payload, "check": check_upgrade, "upgrade": upgrade, "rollback": rollback}
    actions[args.action](*args.paths)
