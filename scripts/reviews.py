"""Hand off a frozen diff to independent reviewers. No network, model or approval service."""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re

from scripts import workflow

ROLES = {
    "light": ["architecture"],
    "normal": ["architecture", "business"],
    "core": ["architecture", "business", "data"],
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def text(record, field):
    value = record.get(field)
    require(isinstance(value, str) and value.strip(), "Missing " + field)
    return value.strip()


def identity(record):
    return sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()


def request(plan, authors, previous=None):
    require(
        isinstance(authors, list) and authors and all(isinstance(a, str) and a.strip() for a in authors),
        "Identify controller and implementers",
    )
    roles = list(ROLES[plan["risk"]])
    pending = {}
    if previous:
        require(
            previous["head"] != plan["head"] and previous["base"] == plan["base"],
            "A repair requires a new commit on the same review base",
        )
        pending = previous["pending"]
        roles = sorted(set(roles).union(pending))
        authors = sorted(set(authors + previous["authors"]))
    return dict(
        head=plan["head"],
        base=plan["base"],
        risk=plan["risk"],
        roles=roles,
        authors=authors,
        pending=pending,
        previous=identity(previous) if previous else None,
    )


def evaluate(req, reports):
    require(set(reports) == set(req["roles"]), "Independent review unavailable or extra role")
    identities = {a.strip().casefold() for a in req["authors"]}
    issues = {}
    pending = {}
    for role in req["roles"]:
        report = reports[role]
        require(
            report.get("role") == role
            and report.get("head") == req["head"]
            and report.get("request") == identity(req),
            f"Stale or misassigned {role} review",
        )
        reviewer = text(report, "reviewer").casefold()
        require(reviewer not in identities, "Author or duplicate reviewer")
        identities.add(reviewer)
        text(report, "evidence")
        require(
            type(report.get("findings")) is list and type(report.get("rechecks")) is list,
            "Explicit findings and rechecks required",
        )
        open_keys = set(req["pending"].get(role, []))
        for check in report["rechecks"]:
            key = text(check, "key")
            require(key in open_keys, "Unexpected retest")
            text(check, "fix")
            text(check, "evidence")
            open_keys.remove(key)
        for item in report["findings"]:
            key = text(item, "key")
            require(re.fullmatch(r"[a-z0-9-]+", key), "Use a stable root cause key")
            for field in ("location", "trigger", "impact", "evidence"):
                text(item, field)
            level = item.get("severity")
            require(
                level in ("P0", "P1", "P2", "P3")
                and type(item.get("hard")) is bool
                and item.get("confidence") in ("high", "medium", "low"),
                "Invalid severity, hard or confidence",
            )
            issues.setdefault(key, []).append(dict(item, role=role))
            if level in ("P0", "P1") or item["hard"]:
                open_keys.add(key)
        if open_keys:
            pending[role] = sorted(open_keys)
    return dict(
        head=req["head"],
        base=req["base"],
        authors=req["authors"],
        issues=issues,
        pending=pending,
        passed=not pending,
        request=identity(req),
        reports=identity(reports),
    )


def unique_fields(pairs):
    obj = {}
    for key, value in pairs:
        require(key not in obj, f"Duplicate field: {key}")
        obj[key] = value
    return obj


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_fields)


def prepare(folder, base, authors, previous_folder=None):
    plan = workflow.plan(base)
    workflow.ready(plan)
    previous = inspect(previous_folder) if previous_folder else None
    if previous:
        workflow.git("merge-base", "--is-ancestor", previous["head"], plan["head"])
    req = request(plan, authors, previous)
    if previous:
        req["previous_folder"] = os.path.relpath(previous_folder.resolve(), folder.resolve())
    workflow.new_folder(folder)
    with (folder / "request.json").open("x", encoding="utf8") as f:
        json.dump(req, f, indent=2, ensure_ascii=False)
    return dict(req, request=identity(req))


def inspect(folder, plan=None, *, seen=frozenset()):
    folder = folder.resolve()
    require(folder not in seen, "Cycle in review history")
    require((folder / "request.json").is_file(), "Missing original review request")
    req = read(folder / "request.json")
    if req["previous"] is not None:
        link = Path(text(req, "previous_folder"))
        require(not link.anchor, "Expected relative review path")
        previous = inspect(folder / link, seen=seen | {folder})
        require(req["previous"] == identity(previous), "Changed previous review")
        require(req["pending"] == previous["pending"], "Changed pending issues")
        require(set(previous["authors"]) <= set(req["authors"]), "Missing previous authors")
        require(req["base"] == previous["base"] and req["head"] != previous["head"], "Wrong review chain")
        for sha in (req["base"], previous["head"], req["head"]):
            require(re.fullmatch("[a-f0-9]{40}", sha), "Expected full Git commit")
        workflow.git("merge-base", "--is-ancestor", previous["head"], req["head"])
    else:
        require(not req["pending"] and "previous_folder" not in req, "Incomplete review history")
    if seen:
        for sha in (req["base"], req["head"]):
            require(re.fullmatch("[a-f0-9]{40}", sha), "Expected full Git commit")
        workflow.git("merge-base", "--is-ancestor", req["base"], req["head"])
        changes = workflow.git("diff", "--no-renames", "--name-only", "-z", req["base"], req["head"])
        require(workflow.risk_for(filter(None, changes.split("\0"))) == req["risk"], "Wrong previous risk")
    if plan is not None:
        require(all(req[k] == plan[k] for k in ("head", "base", "risk")), "Wrong review version")
    roles = set(ROLES[req["risk"]]).union(req["pending"])
    require(roles <= set(ROLES["core"]), "Unknown review role")
    allowed = {"request.json", *(role + ".json" for role in roles)}
    require(
        all(p.name in allowed and p.is_file() and not p.is_symlink() for p in folder.iterdir()),
        "Unexpected review file; resolve extra opinions before continuing",
    )
    require(set(req["roles"]) == roles and req["authors"], "Incomplete review request")
    reports = {}
    for role in roles:
        path = folder / (role + ".json")
        require(path.is_file(), f"Missing independent review: {role}")
        reports[role] = read(path)
    return evaluate(req, reports)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare", "check"])
    parser.add_argument("folder", type=Path)
    parser.add_argument("--base", default="main")
    parser.add_argument("--authors", nargs="+")
    parser.add_argument("--previous", type=Path)
    args = parser.parse_args()
    if args.action == "prepare":
        result = prepare(args.folder, args.base, args.authors, args.previous)
    else:
        plan = workflow.plan(args.base)
        workflow.ready(plan)
        result = inspect(args.folder, plan)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    if result.get("passed") is False:
        raise SystemExit("Open blocking issues or missing independent retests")


if __name__ == "__main__":
    main()
