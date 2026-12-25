"""Cover new files by package; the finite list below may shrink, never grow by default."""
import ast
from importlib.util import resolve_name
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2] / "markush"
DOMAINS = ("chem", "formulas", "claims", "jobs", "revisions", "substituents")
ADAPTERS = ("fastapi", "docx", "markush.api", "markush.routes", "markush.stage1_api", "markush.agents.providers")

# Mixed entry points from the original application. Pin individual edges, not entire folders.
EXISTING = {
    "claims.layer_review": {"fastapi", "markush.agents.providers"},
    "claims.layering": {"fastapi"},
    "claims.manuscript": {"fastapi", "markush.agents.providers"},
    "claims.prior_art": {"fastapi"},
    "formulas.designs.comparison": {"markush.api"},
    "formulas.designs.intake": {"fastapi"},
    "formulas.designs.proposals": {"markush.agents.providers"},
    "formulas.designs.runs": {"fastapi"},
    "jobs.documents": {"markush.agents.providers"},
    "jobs.models": {"fastapi"},
    "revisions.commit": {"markush.agents.providers"},
    "revisions.queries": {"fastapi"},
    "substituents.review.assignments": {"fastapi"},
    "substituents.review.cut_preview": {"fastapi"},
    "substituents.review.handlers": {"fastapi", "markush.api"},
    "substituents.review.recovery": {"fastapi"},
    "substituents.review.stereo": {"fastapi"},
    "substituents.review.word": {"docx"},
}


def adapter_edges(source: str, package: str) -> set[str]:
    targets = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            targets.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = resolve_name("." * node.level + (node.module or ""), package)
            targets.update(f"{module}.{alias.name}" for alias in node.names)
    return {edge for edge in ADAPTERS if any(name == edge or name.startswith(edge + ".") for name in targets)}


def test_only_recorded_adapter_edges():
    found = {}
    for folder in DOMAINS:
        for path in (ROOT / folder).rglob("*.py"):
            relative = path.relative_to(ROOT)
            module = ".".join(relative.with_suffix("").parts)
            package = ".".join(("markush", *relative.parent.parts))
            edges = adapter_edges(path.read_text(encoding="utf8"), package)
            if edges:
                found[module] = edges
    assert found == EXISTING


@pytest.mark.parametrize(("statement", "edge"), [
    ("from ...api import design_comparison", "markush.api"),
    ("from markush import api as endpoints", "markush.api"),
    ("import docx.shared", "docx"),
    ("from fastapi import HTTPException", "fastapi"),
    ("from markush.agents import providers", "markush.agents.providers"),
])
def test_adapter_imports_inside_functions_are_detected(statement, edge):
    assert adapter_edges("def nested():\n    " + statement, "markush.formulas.designs") == {edge}
