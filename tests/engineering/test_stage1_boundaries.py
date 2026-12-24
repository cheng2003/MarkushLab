"""Keep Stage 1 chemistry reusable by workers, preview handlers and offline tests."""
import ast
from importlib.util import resolve_name
from pathlib import Path
import subprocess
import sys

from markush.stage1_drawing import catalog_version
from markush.stage1_validation import failed_assignments

ROOT = Path(__file__).parents[2] / "markush"


DOMAIN_FILES = ("stage1_", "chain_", "drawing_", "cut_", "linked_", "scope_", "chemistry",
                "chem_", "claim_coverage", "fragment_split", "core_edit", "site_mapping")
# Track responsibilities across moves. HTTP adapters (for example cut_preview)
# live next to their business feature but are not calculation modules.
DOMAIN_MODULES = {
    "formulas": {"core_edit", "names", "selection"},
    "formulas/designs": {"chain_length"},
    "substituents/matching": {
        "cut_preferences", "cut_rules", "linked_positions", "linked_graph", "linked_review",
        "linked_solver", "linked_topology", "site_mapping", "candidates", "repair",
    },
    "substituents/fragments": {"split"},
    "substituents/review": {"anchors"},
    "revisions": {"assessments", "changes", "commit", "decisions", "lineage",
                  "constraint_transfer", "mutations", "validation"},
    "claims": {"coverage", "scope_combinations", "scope_progress", "clauses", "scope_audit",
               "subdefinitions", "text_audit"},
    "agents": {"chain_advisor", "chain_session", "chain_tools", "drawing_advisor",
               "drawing_assist", "scaffold_assist"},
    "exports": {"claim_readback"},
}
FORBIDDEN = {"fastapi", "routes", "stage1_api", "markush.routes", "markush.api", "markush.stage1_api"}


def invalid_imports(source: str, package: str) -> list[int]:
    invalid = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            module = resolve_name("." * node.level + (node.module or ""), package)
            imports = [module, *(f"{module}.{a.name}" for a in node.names)]
            private = module.startswith("markush") and any(a.name.startswith("_") for a in node.names)
        elif isinstance(node, ast.Import):
            imports = [a.name for a in node.names]
            private = False
        else:
            continue
        if private or any(name == dep or name.startswith(dep + ".") for dep in FORBIDDEN for name in imports):
            invalid.append(node.lineno)
    return invalid


def test_domain_boundaries():
    violations = []
    for file in ROOT.rglob("*.py"):
        path = file.relative_to(ROOT)
        group = path.parent.as_posix()
        legacy = group == "." and file.stem.startswith(DOMAIN_FILES)
        domain = path.parts[0] == "chem" or group.startswith("substituents/drawing")
        if not (legacy or domain or file.stem in DOMAIN_MODULES.get(group, set())):
            continue
        package = ".".join(("markush", *path.parts[:-1]))
        for line in invalid_imports(file.read_text("utf8"), package):
            violations.append((str(path), line))
    assert not violations


def test_nested_reverse_dependency_cannot_hide_in_a_function():
    for statement in ("from .. import routes as r", "import fastapi.responses as x",
                      "from markush.api import drawings", "from ..stage1_api import selection"):
        assert invalid_imports("def f():\n    " + statement, "markush.chem") == [2]
    assert not invalid_imports("from .sites import example", "markush.chem")


def test_only_old_over_budget_x_catalogs_need_recalculation():
    choices = {f"X{i}": ["N", "CH"] for i in range(1, 6)}
    assert catalog_version({"atom_choices": choices}) != catalog_version({})
    choices.pop("X5")
    assert catalog_version({"atom_choices": choices}) == catalog_version({})


def test_missing_structures_omitted_claims_and_assignment_errors_all_hold_back_rows():
    result = dict(verified_ids=["A", "B", "C"], draft_scope={"missing_ids":["B"]},
                  validation={"issues":[{"id":"C"}, {"id":"unrelated"}]})
    assert failed_assignments(result, "ABCD") == set("BCD")


def test_standalone_matrix_does_not_load_services():
    script = """
import sys
from markush.substituents.review import matrix
blocked = {"markush.work", "markush.storage", "markush.agents.providers.workbuddy_sdk", "fastapi", "docx"}
assert not (blocked & sys.modules.keys()), sorted(blocked & sys.modules.keys())
"""
    subprocess.run([sys.executable, "-B", "-c", script], check=True, cwd=ROOT.parent)
