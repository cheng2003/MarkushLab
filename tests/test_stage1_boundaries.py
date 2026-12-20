"""Keep Stage 1 chemistry reusable by workers, preview handlers and offline tests."""
import ast
from pathlib import Path

from markush.stage1_drawing import catalog_version
from markush.stage1_validation import failed_assignments

ROOT = Path(__file__).parents[1] / "markush"


def test_domain_boundaries():
    violations = []
    for file in ROOT.glob("*.py"):
        if not file.stem.startswith(("stage1_", "chain_", "drawing_", "cut_", "linked_", "scope_",
                                     "chemistry", "chem_", "claim_coverage", "fragment_split", "core_edit", "site_mapping")):
            continue
        for node in ast.walk(ast.parse(file.read_text("utf8"))):
            if isinstance(node, ast.ImportFrom):
                invalid = (node.module or "").split(".")[0] in {"fastapi", "routes", "stage1_api"}
                invalid |= bool(node.level and any(a.name.startswith("_") for a in node.names))
            elif isinstance(node, ast.Import):
                invalid = any(a.name.split(".")[0] == "fastapi" for a in node.names)
            else:
                continue
            if invalid:
                violations.append((file.name, node.lineno, ast.unparse(node)))
    assert not violations


def test_only_old_over_budget_x_catalogs_need_recalculation():
    choices = {f"X{i}": ["N", "CH"] for i in range(1, 6)}
    assert catalog_version({"atom_choices": choices}) != catalog_version({})
    choices.pop("X5")
    assert catalog_version({"atom_choices": choices}) == catalog_version({})


def test_missing_structures_omitted_claims_and_assignment_errors_all_hold_back_rows():
    result = dict(verified_ids=["A", "B", "C"], draft_scope={"missing_ids":["B"]},
                  validation={"issues":[{"id":"C"}, {"id":"unrelated"}]})
    assert failed_assignments(result, "ABCD") == set("BCD")
