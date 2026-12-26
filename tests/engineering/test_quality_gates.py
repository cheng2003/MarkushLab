"""Exercise the checks themselves, with deliberately broken synthetic inputs."""
import copy
from pathlib import Path
import re
from urllib.parse import unquote

import pytest

from scripts.check_contracts import check

ROOT = Path(__file__).resolve().parents[2]


def broken_links(document: Path) -> list[str]:
    broken = []
    for target in re.findall(r"\]\(([^)\s]+)\)", document.read_text(encoding="utf8")):
        if "://" in target or target.startswith(("mailto:", "#")):
            continue
        path, _, anchor = unquote(target).partition("#")
        dest = document.parent / path
        if not dest.is_file():
            broken.append(target)
        elif anchor and dest.suffix == ".md":
            headings = re.findall(r"^#+\s+(.*)$", dest.read_text(encoding="utf8"), re.MULTILINE)
            if anchor not in [re.sub(r"[^\w -]", "", h.lower()).replace(" ", "-") for h in headings]:
                broken.append(target)
    return broken


@pytest.mark.parametrize("key", ["api", "assets", "tests"])
def test_losing_an_existing_contract_fails(key):
    initial = dict(api={"paths": {"/demo": {}}}, assets=["template.xlsx"], tests=["tests/example.py::test_it"])
    current = copy.deepcopy(initial)
    assert not check(initial, current)
    current[key].clear()
    assert check(initial, current)


def test_invalid_document_links_are_detected(tmp_path):
    index = tmp_path / "index.md"
    index.write_text("[manual](manual.md#setup)")
    assert broken_links(index)
    manual = tmp_path / "manual.md"
    manual.write_text("# Help")
    assert broken_links(index)
    manual.write_text("# Setup")
    assert not broken_links(index)


@pytest.mark.parametrize("key", ["schema", "legacy", "browser", "node"])
def test_extended_inventory_rejects_removed_entries(key):
    initial = dict(api={}, schema={"projects": "CREATE TABLE projects(id)"}, legacy=["workspace"],
                   browser=["opens", "opens"], node=["previews"])
    current = copy.deepcopy(initial)
    if key == "schema":
        current[key]["projects"] += " changed"
    else:
        current[key].pop()
    assert check(initial, current)
    assert not check(initial, initial)


def test_extended_inventory_rejects_redirecting_a_retained_alias():
    original = dict(api={}, legacy=["old"], legacy_targets={"markush.old": "markush.current.one"})
    changed = dict(original, legacy_targets={"markush.old": "markush.other.two"})
    assert check(original, changed) == ["Changed compatibility target: markush.old (expected markush.current.one)"]
    assert not check(original, original)


def test_only_declared_rule_state_addition_is_accepted():
    from scripts.check_contracts import RULE_STATE_ADDITION

    original = dict(api={}, schema={"projects": "CREATE TABLE projects(id)"})
    migrated = dict(api={}, schema=original["schema"] | RULE_STATE_ADDITION)
    assert not check(original, migrated)
    for name in migrated["schema"]:
        changed = dict(api={}, schema={**migrated["schema"], name: "changed"})
        assert check(original, changed) == ["Database schema changed"]
    assert check(migrated, original) == ["Database schema changed"]
    unexpected = dict(api={}, schema={**migrated["schema"], "unexpected": "CREATE TABLE unexpected(id)"})
    assert check(original, unexpected) == ["Database schema changed"]


def test_browser_inventory_identifies_suites_and_skips():
    from scripts.check_contracts import _browser_cases

    spec = dict(title="select", tests=[dict(projectName="edge", expectedStatus="skipped")])
    cases = _browser_cases([dict(file="tests/choose.spec.js", suites=[dict(title="restore", specs=[spec])])])
    assert cases == ["tests/choose.spec.js › restore › select › edge › skipped"]


def test_agent_links():
    assert not broken_links(ROOT / "AGENTS.md")


def test_five_maintained_guides():
    names = {"ARCHITECTURE.md", "BUSINESS_RULES.md", "DEVELOPMENT.md", "DEPLOYMENT.md"}
    docs = ROOT / "docs"
    assert {p.name for p in docs.glob("*.md") if p.name not in {
        "colleague-skill-review-20261118.md", "stage-01-feedback-20261118.md",
        "stage-01.md", "stage-02.md", "stage-02-target-draft.md",
    }} == names
    for path in [ROOT / "README.md", *(docs / name for name in names)]:
        assert not broken_links(path), (path, broken_links(path))
