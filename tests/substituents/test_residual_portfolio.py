"""A new partition must close the entire residual without competing with old rows."""

from copy import deepcopy
import pytest
from tests.support.missing_site import drawing, CORE
from markush.substituents.drawing import recovery_advice as recovery

INPUTS = ("COc1ncc(F)cc1", "Fc1ccccc1", "Clc1ccccc1", "FC1CCCCC1", "ClC1CCCCC1")


def test_two_residual_series_and_one_protected_baseline():
    t, rows = drawing(CORE, INPUTS)
    before = deepcopy((t, rows))
    r = recovery.recovery_advice("test", t, rows, eligible=True)
    assert (t, rows) == before
    assert r["options"] == []
    plan = r["portfolio"]
    assert len(plan["series"]) == 2
    assert plan["gained"] == ["M1", "M2", "M3", "M4"] and plan["retained"] == 1
    assert plan["scope_complete"] and not plan["extra_count"]
    assert "preview_id" not in plan and "assignments" not in str(plan)
    for entry in plan["series"]:
        assert entry["core"] and set(entry["examples"]) <= set(entry["ids"]) and len(entry["examples"]) == 2
    t["protected_ids"] = ["M0"]
    assert not recovery.recovery_advice("test", t, rows, eligible=True).get("portfolio")


@pytest.mark.parametrize("kind", ["ambiguous", "stereo", "missing", "overlap", "stopped"])
def test_cross_group_negatives_are_mandatory(monkeypatch, kind):
    trial, rows = drawing(CORE, INPUTS)
    original = recovery.catalog

    def damage(payload):
        other = original(payload)
        if kind == "ambiguous":
            other["families"] = [{}]
        if kind == "stereo":
            other["pending"][0]["code"] = "stereo_conflict"
        if kind == "missing":
            other["pending"].pop()
        if kind == "overlap":
            other["auto"]["M0"] = trial["auto"]["M0"]
        if kind == "stopped":
            other["network"] = {"blocked": True}
        return other

    monkeypatch.setattr(recovery, "catalog", damage)
    report = recovery.recovery_advice("test", trial, rows, eligible=True)
    assert not report.get("portfolio") and not report["options"]


def test_do_not_claim_partial_or_duplicate_membership():
    trial, rows = drawing(CORE, (*INPUTS, "CCNCC"))
    assert not recovery.recovery_advice("test", trial, rows, eligible=True).get("portfolio")
    trial, rows = drawing(CORE, INPUTS)
    assert not recovery.recovery_advice("test", trial, rows, eligible=False).get("portfolio")
    assert not recovery.recovery_advice("test", trial, rows, eligible=True, seconds=0).get("portfolio")
    assert not recovery.recovery_advice("test", trial, rows + [rows[0]], eligible=True).get("portfolio")


def test_failed_single_edit_can_be_replaced_by_verified_partition():
    t, rows = drawing(CORE, INPUTS)
    p = recovery.recovery_advice(
        "test", t, rows, eligible=True, proposals=[{"core": "CC", "recovered_ids": []}]
    )
    assert p["portfolio"]["retained"] == 1 and not p["options"]


def test_representative_fallback_uses_complete_series(monkeypatch):
    t, rows = drawing(CORE, (*INPUTS, "Brc1ccccc1", "Ic1ccccc1", "Cc1ccccc1"))
    original = recovery._series

    def fail_seed(families, deadline):
        if len(families[0][1]) == 4:
            return None
        return original(families, deadline)

    monkeypatch.setattr(recovery, "_series", fail_seed)
    p = recovery.recovery_advice("test", t, rows, eligible=True)
    assert p["portfolio"]["series"][0]["basis"] == "该组全部分子"
    assert len(p["portfolio"]["gained"]) == 7
