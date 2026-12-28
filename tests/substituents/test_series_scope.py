"""Scope status and assignment coverage are independent."""

import pytest
from markush.substituents.drawing import recovery_advice as recovery
from markush import work
from tests.support.missing_site import drawing, CORE


@pytest.mark.parametrize("key", ["M0", "M2", "status", "unverified", "coverage", "incomplete"])
@pytest.mark.parametrize("additional", [(), ("FC1CCCCC1", "ClC1CCCCC1")])
def test_evidence_rejects_missing_scope_even_when_every_row_rebuilds(monkeypatch, key, additional):
    trial, rows = drawing(CORE, ("COc1ncc(F)cc1", "Fc1ccccc1", "Clc1ccccc1", *additional))
    raw = work.calculate
    calls = []

    def calculate(*args, **kwargs):
        p = raw(*args, **kwargs)
        calls.append(True)
        assert len(p["verified_ids"]) == len(rows)
        if key == "unverified":
            p["draft_scope"].update(complete=False, unverified_ids=["M0"])
        elif key == "coverage":
            p["draft_scope"]["covered_ids"].pop()
        elif key == "incomplete":
            p["draft_scope"]["complete"] = False
            p["validation"]["status"] = "partial"
            p["validation"]["checks"]["scope"] = False
        elif key == "status":
            p["validation"]["status"] = "needs_correction"
        else:
            p["draft_scope"].update(complete=True, missing_ids=[key])
        return p

    monkeypatch.setattr(work, "calculate", calculate)
    result = recovery.recovery_advice("test", trial, rows, eligible=True)
    assert calls
    if key == "incomplete":
        plan = result["portfolio"] if additional else result["options"][0]
        assert not plan["scope_complete"] and plan["extra_count"] is None
    else:
        assert not result.get("portfolio") and not result["options"]
