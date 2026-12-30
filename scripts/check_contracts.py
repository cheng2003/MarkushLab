"""Freeze reproducible API, test and client asset inventories outside the application."""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any

ROOT = Path(__file__).resolve().parents[1]

# The global rule snapshot and its audit lookup are additive. Existing objects still match exactly.
RULE_STATE_ADDITION = {
    "generalization_rule_state": """CREATE TABLE generalization_rule_state(
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    config TEXT NOT NULL, token TEXT NOT NULL,
    publication_id INTEGER REFERENCES audit(id)
)""",
    "generalization_rule_audit": "CREATE INDEX generalization_rule_audit ON audit(id DESC) "
    "WHERE action IN ('generalization.rules.update','generalization.rules.migrate')",
}


def _browser_cases(suites: list[dict]) -> list[str]:
    cases = []

    def visit(suite: dict, parents: tuple[str, ...]) -> None:
        titles = (*parents, suite["title"]) if parents else (suite["file"].replace("\\", "/"),)
        for spec in suite.get("specs", []):
            for test in spec["tests"]:
                case = (*titles, spec["title"], test["projectName"], test["expectedStatus"])
                cases.append(" › ".join(case))
        for child in suite.get("suites", []):
            visit(child, titles)

    for suite in suites:
        visit(suite, ())
    return sorted(cases)


def _node_cases(tap: str) -> list[str]:
    """Only a complete, flat run of the frontend unit suite is valid evidence."""
    rows = re.findall(r"^ok (\d+) - (.+)$", tap, re.MULTILINE)
    count = len(rows)
    expected = {"tests": count, "pass": count, "fail": 0, "cancelled": 0, "skipped": 0, "todo": 0}
    if (
        not rows
        or [int(number) for number, _ in rows] != list(range(1, count + 1))
        or re.search(r"^not ok |^ok .+ #\s*(SKIP|TODO)\b", tap, re.MULTILINE | re.IGNORECASE)
        or any(re.findall(rf"^# {key} (\d+)\s*$", tap, re.MULTILINE) != [str(value)]
               for key, value in expected.items())
    ):
        raise ValueError("Incomplete Node execution")
    return sorted(name for _, name in rows)


def _frontend_cases() -> dict[str, list[str]]:
    front = ROOT / "frontend"
    options = dict(cwd=front, text=True, encoding="utf8")
    listing = subprocess.check_output(
        ["node", "node_modules/@playwright/test/cli.js", "test", "--list", "--reporter=json"], **options
    )
    browser = _browser_cases(json.loads(listing)["suites"])
    files = sorted(p.relative_to(front).as_posix() for p in (front / "unit").glob("*.test.*"))
    if not files or not browser:
        raise RuntimeError("Empty frontend inventory")
    tap = subprocess.check_output(["node", "--test", "--test-reporter=tap", *files], **options)
    unit = _node_cases(tap)
    return {"browser": browser, "node": unit}


def snapshot(*, extended: bool = False) -> dict[str, Any]:
    os.environ["MARKUSH_LOCAL_ONLY"] = "1"
    from markush.app import create_app

    with tempfile.TemporaryDirectory() as folder:
        base = Path(folder)
        app = create_app(data_dir=base / "data", static_dir=base / "static", run_worker=False)
        contract = app.openapi()
        extra = {}
        if extended:
            from markush.projects.navigation import initialize
            from scripts.diagnostics.compatibility import alias_targets

            store = app.state.store
            store.initialize()
            initialize(store)
            with store.connection() as db:
                extra["schema"] = dict(db.execute("SELECT name,sql FROM sqlite_master WHERE sql IS NOT NULL"))
            extra["legacy"] = sorted(p.stem for p in (ROOT / "markush/_compat").glob("*.py") if p.stem != "__init__")
            extra["legacy_targets"] = alias_targets()
            extra.update(_frontend_cases())
    collected = subprocess.check_output(
        [sys.executable, "-m", "pytest", "-q", "--collect-only", "tests"],
        cwd=ROOT, text=True, encoding="utf8", env=dict(os.environ, PYTHONUTF8="1"),
    )
    nodes = sorted(line for line in collected.splitlines() if line.startswith("tests/") and "::" in line)
    if not nodes or not contract["paths"]:
        raise RuntimeError("Empty inventory")
    assets = sorted(p.relative_to(ROOT).as_posix() for folder in ("markush/assets", "frontend/src")
                    for p in (ROOT / folder).rglob("*") if p.suffix in {".json", ".xlsx", ".svg", ".png"})
    return {"api": contract, "tests": nodes, "assets": assets, **extra}


def _adds_manual_confirmation(before: dict, after: dict) -> bool:
    """Only the four existing request models may gain the optional confirmation list."""
    expected = deepcopy(before)
    schemas = expected.get("components", {}).get("schemas", {})
    for name in ("DrawingPreview", "DrawingScratch", "DrawingComparison", "DrawingLesson"):
        model = schemas.get(name, {})
        properties = model.get("properties")
        if not isinstance(properties, dict):
            return False
        additions = {"manual_ids": "Manual Ids"}
        if name == "DrawingScratch":
            additions["suspended_manual_ids"] = "Suspended Manual Ids"
        for key, title in additions.items():
            if key in properties or key in model.get("required", []):
                return False
            properties[key] = {
                "type": "array",
                "items": {"type": "string"},
                "maxItems": 1000,
                "title": title,
            }
    return after == expected


def _adds_fragment_reselection(before: dict, after: dict) -> bool:
    """Only FragmentPick may opt into changing a verified previous batch."""
    expected = deepcopy(before)
    model = expected.get("components", {}).get("schemas", {}).get("FragmentPick", {})
    properties = model.get("properties")
    if (not isinstance(properties, dict) or "replace_previous" in properties
            or "replace_previous" in model.get("required", [])):
        return False
    properties["replace_previous"] = {"default": False, "title": "Replace Previous", "type": "boolean"}
    return after == expected


def _adds_guide(before: dict, after: dict) -> bool:
    """Only mirror the original learn operation and add a default-off flag."""
    expected = deepcopy(before)
    root = "/api/projects/{project}/batches/{batch}/drawing/"
    paths = expected.get("paths", {})
    model = expected.get("components", {}).get("schemas", {}).get("DrawingLesson", {})
    properties = model.get("properties", {})
    if (root+"guide" in paths or "post" not in paths.get(root+"learn", {})
            or not properties or "refine" in properties or "refine" in model.get("required", [])):
        return False
    guide = deepcopy(paths[root+"learn"]["post"])
    guide.update(summary="Guide Drawing", operationId="guide_drawing_api_projects__project__batches__batch__drawing_guide_post")
    paths[root+"guide"] = {"post": guide}
    properties["refine"] = {"default":False,"title":"Refine","type":"boolean"}
    return after == expected or _adds_manual_confirmation(expected, after)


def _adds_preview_agent(before: dict, after: dict) -> bool:
    """Permit exactly one read-only route and the local-only lesson fields."""
    expected = deepcopy(before)
    root = "/api/projects/{project}/batches/{batch}/drawing/"
    paths = expected.get("paths", {})
    schemas = expected.get("components", {}).get("schemas", {})
    model = schemas.get("DrawingLesson", {})
    props = model.get("properties", {})
    if (
        root + "agent" in paths
        or "post" not in paths.get(root + "assist", {})
        or "DrawingAssist" not in schemas
        or not props
        or {"coach", "project_rule"}.intersection([*props, *model.get("required", [])])
        or {"ProjectPreference", "PreviewAdvice"}.intersection(schemas)
    ):
        return False
    operation = deepcopy(paths[root + "assist"]["post"])
    operation.update(
        summary="Advise Preview",
        operationId="advise_preview_api_projects__project__batches__batch__drawing_agent_post",
    )
    content = operation.get("requestBody", {}).get("content", {}).get("application/json", {})
    if content.get("schema") != {"$ref": "#/components/schemas/DrawingAssist"}:
        return False
    content["schema"] = {"$ref": "#/components/schemas/PreviewAdvice"}
    paths[root + "agent"] = {"post": operation}
    advice = deepcopy(schemas["DrawingAssist"])
    advice["title"] = "PreviewAdvice"
    for key, title in (("use_model", "Use Model"), ("consent", "Consent")):
        advice["properties"][key] = {"type": "boolean", "default": False, "title": title}
    schemas["PreviewAdvice"] = advice
    digest = {"type": "string", "pattern": "^[a-f0-9]{64}$"}
    schemas["ProjectPreference"] = {
        "title": "ProjectPreference",
        "type": "object",
        "additionalProperties": False,
        "required": ["basis", "sites", "groups"],
        "properties": {
            "basis": {**digest, "title": "Basis"},
            "sites": {
                "title": "Sites", "type": "array", "maxItems": 6,
                "items": {"type": "string", "pattern": "^R[1-9][0-9]{0,8}$"},
            },
            "groups": {
                "title": "Groups", "type": "array", "minItems": 1, "maxItems": 12,
                "items": {"type": "array", "minItems": 1, "maxItems": 128, "items": digest},
            },
        },
    }
    props["coach"] = {"type": "boolean", "default": False, "title": "Coach"}
    props["project_rule"] = {"anyOf": [{"$ref": "#/components/schemas/ProjectPreference"}, {"type": "null"}]}
    # JSON booleans and numbers are distinct even when Python treats them as equal.
    return json.dumps(after, sort_keys=True) == json.dumps(expected, sort_keys=True)


def _adds_preview_permission(before: dict, after: dict) -> bool:
    """Only a version-checked manager action may change the project grant."""
    expected = deepcopy(before)
    paths = expected.get("paths", {})
    schemas = expected.get("components", {}).get("schemas", {})
    root = "/api/projects/{project}/"
    name = "ProjectPreviewPermission"
    endpoint = root + "preview-permission"
    operations = deepcopy(paths.get(root + "members", {}))
    if endpoint in paths or name in schemas or set(operations) != {"get", "put"}:
        return False
    operations["get"].update(
        summary="Preview Permission",
        operationId="preview_permission_api_projects__project__preview_permission_get",
    )
    operations["put"].update(
        summary="Set Preview Permission",
        operationId="set_preview_permission_api_projects__project__preview_permission_put",
    )
    content = operations["put"].get("requestBody", {}).get("content", {}).get("application/json", {})
    if content.get("schema") != {"$ref": "#/components/schemas/Member"}:
        return False
    content["schema"] = {"$ref": "#/components/schemas/" + name}
    paths[endpoint] = operations
    schemas[name] = {
        "title": name,
        "type": "object",
        "additionalProperties": False,
        "required": ["allow_anonymous", "expected_version"],
        "properties": {
            "allow_anonymous": {"title": "Allow Anonymous", "type": "boolean"},
            "expected_version": {
                "title": "Expected Version",
                "type": "integer",
                "minimum": 0.0,
                "maximum": 9_007_199_254_740_991.0,
            },
        },
    }
    return json.dumps(after, sort_keys=True) == json.dumps(expected, sort_keys=True)


def _adds_formula_imports(before: dict, after: dict) -> bool:
    """Permit only the scoped history and the same upload with a source label."""
    expected = deepcopy(before)
    paths = expected.get("paths", {})
    schemas = expected.get("components", {}).get("schemas", {})
    endpoint = "/api/projects/{project}/batches/{batch}/workspace/formulas"
    old = "Body_read_formula_api_workspace_formula_post"
    operation = "import_formula_api_projects__project__batches__batch__workspace_formulas_post"
    new = "Body_" + operation
    upload = deepcopy(paths.get("/api/workspace/formula", {}).get("post", {}))
    field = upload.get("requestBody", {}).get("content", {}).get("multipart/form-data", {})
    if endpoint in paths or new in schemas or old not in schemas or field.get("schema") != {
        "$ref": "#/components/schemas/" + old
    }:
        return False
    params = [
        {"name": name, "in": "path", "required": True, "schema": {"type": "string", "title": name.title()}}
        for name in ("project", "batch")
    ]
    field["schema"] = {"$ref": "#/components/schemas/" + new}
    upload.update(summary="Import Formula", operationId=operation, parameters=params)
    schemas[new] = deepcopy(schemas[old])
    schemas[new]["title"] = new
    schemas[new]["properties"]["pasted"] = {"title": "Pasted", "type": "boolean", "default": False}
    paths[endpoint] = {
        "post": upload,
        "get": {
            "summary": "Recent Formulas",
            "operationId": "recent_formulas_api_projects__project__batches__batch__workspace_formulas_get",
            "responses": upload.get("responses"),
            "parameters": params + [
                {"in": "query", "name": "offset", "required": False,
                 "schema": {"default": 0, "maximum": 2147483647, "minimum": 0, "title": "Offset", "type": "integer"}},
                {"in": "query", "name": "item", "required": False, "schema": {
                    "anyOf": [{"maxLength": 64, "type": "string"}, {"type": "null"}], "title": "Item"}},
            ],
        },
    }
    return json.dumps(after, sort_keys=True) == json.dumps(expected, sort_keys=True)


FORMULA_IMPORT_ADDITION = {
    "workspace_formula_imports": """CREATE TABLE workspace_formula_imports(
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
    batch_id TEXT NOT NULL REFERENCES batches(id), actor TEXT NOT NULL REFERENCES users(id),
    identity TEXT NOT NULL, received INTEGER NOT NULL, name TEXT NOT NULL, snapshot TEXT NOT NULL,
    UNIQUE(project_id,batch_id,actor,identity))"""
}


def check(baseline: dict, current: dict) -> list[str]:
    errors = []
    if (current["api"] != baseline["api"]
            and not _adds_fragment_reselection(baseline["api"], current["api"])
            and not _adds_manual_confirmation(baseline["api"], current["api"])
            and not _adds_guide(baseline["api"], current["api"])
            and not _adds_preview_agent(baseline["api"], current["api"])
            and not _adds_preview_permission(baseline["api"], current["api"])
            and not _adds_formula_imports(baseline["api"], current["api"])):
        errors.append("API contract changed")
    if "schema" in baseline and current.get("schema") != baseline["schema"]:
        previous = baseline["schema"]
        if not any(
            not previous.keys() & addition.keys() and current.get("schema") == previous | addition
            for addition in (RULE_STATE_ADDITION, FORMULA_IMPORT_ADDITION)
        ):
            errors.append("Database schema changed")
    for name, target in baseline.get("legacy_targets", {}).items():
        if current.get("legacy_targets", {}).get(name) != target:
            errors.append(f"Changed compatibility target: {name} (expected {target})")
    for key in ("assets", "tests", "legacy", "browser", "node"):
        for missing in sorted((Counter(baseline.get(key, [])) - Counter(current.get(key, []))).elements()):
            errors.append(f"Missing {key}: {missing}")
    return errors


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--freeze", type=Path)
    mode.add_argument("--compare", type=Path)
    parser.add_argument("--extended", action="store_true", help="include database, legacy imports, Playwright and Node tests")
    args = parser.parse_args()
    baseline = json.loads(args.compare.read_text(encoding="utf8")) if args.compare else None
    if args.extended and baseline is not None and not {"schema", "browser", "node", "legacy"} <= baseline.keys():
        parser.error("Extended comparison requires an extended baseline")
    result = snapshot(extended=args.extended or (baseline is not None and "schema" in baseline))
    if args.freeze:
        with args.freeze.open("x", encoding="utf8") as handle:
            json.dump(result, handle, ensure_ascii=False, indent=2, sort_keys=True)
    else:
        errors = check(baseline, result)
        if errors:
            raise SystemExit("\n".join(errors))
    print(len(result["api"]["paths"]), "paths,", len(result["tests"]), "tests,", len(result["assets"]), "assets")
    if "schema" in result:
        print({name: len(result[name]) for name in ("schema", "browser", "node", "legacy")})


if __name__ == "__main__":
    main()
