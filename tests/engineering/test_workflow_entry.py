"""A moved or truncated agent entry must not silently detach the workflow."""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
GUIDES = (
    "README.md",
    "docs/ARCHITECTURE.md",
    "docs/BUSINESS_RULES.md",
    "docs/DEVELOPMENT.md",
    "docs/DEPLOYMENT.md",
)


def check_entry(entry):
    for guide in GUIDES:
        assert f"]({guide})" in entry, guide
    for rule in ("低消耗", "独立评审", "回归测试", "禁止", "隔离"):
        assert rule in entry, rule
    assert len(entry.encode()) < 4096


def test_repository_entry():
    check_entry((ROOT / "AGENTS.md").read_text(encoding="utf8"))


@pytest.mark.parametrize("lost", (*GUIDES, "低消耗", "独立评审", "回归测试"))
def test_dropped_rule_or_guide_is_detected(lost):
    source = (ROOT / "AGENTS.md").read_text(encoding="utf8")
    with pytest.raises(AssertionError, match=lost):
        check_entry(source.replace(lost, ""))
