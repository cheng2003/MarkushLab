"""Local preview must cover every row exactly once and never edit the submitted drawing."""

from copy import deepcopy
import pytest
from markush.formulas.designs.review import batch_review, compare_outcomes
from markush.substituents.drawing.recovery_advice import recovery_advice
from markush.substituents.matching.candidates import suggest_missing_site
from tests.support.missing_site import drawing, CORE


def test_membership_is_total_and_exceptions_override_matches():
    records = [dict(id=k, problems=["bad"] if k == "F" else []) for k in "ABCDEFGHI"]
    issues = [
        dict(id=k, code=c)
        for k, c in zip(
            "BCDEFI",
            [
                "template_mismatch",
                "search_limited",
                "stereo_missing",
                "ownership_pending",
                "invalid_input",
                "unknown",
            ],
            strict=True,
        )
    ]
    result = batch_review(records, matched=["A", "G"], ambiguous=["H"], pending=issues, protected=["G"])
    groups = {g["kind"]: g["ids"] for g in result["groups"]}
    assert groups == dict(
        matched=["A"],
        mismatch=["B"],
        unfinished=["C", "E"],
        stereo=["D"],
        invalid=["F"],
        protected=["G"],
        ambiguous=["H"],
        other=["I"],
    )
    assert result["total"] == 9 and result["next"] == "retry"
    assert sorted(k for v in groups.values() for k in v) == list("ABCDEFGHI")
    assert not batch_review(records, matched=[], ambiguous=[], pending=[])["complete"]


def test_compare_distinguishes_new_assignments_from_drift_and_losses():
    before = {"A": ["R1=old"], "B": ["R1=same"], "C": ["R1=lost"]}
    after = {"A": ["R1=other"], "B": ["R1=same"], "D": ["R1=new"]}
    result = compare_outcomes(before, after)
    assert result["changed"] == ["A"] and result["gained"] == ["D"] and result["lost"] == ["C"]
    assert not result["preserved"]
    assert compare_outcomes({"A": ["x", "y"]}, {"A": ["y", "x"]})["preserved"]


def test_existing_substitution_gets_a_read_only_scope_comparison():
    trial, rows = drawing()
    site = suggest_missing_site(trial, rows)
    copy = deepcopy((trial, rows, site))
    result = recovery_advice("demo", trial, rows, proposals=[site], eligible=True)
    assert (trial, rows, site) == copy
    assert result["total"] == 3
    (item,) = result["options"]
    assert item["gained"] == ["M1", "M2"] and item["lost"] == []
    assert item["scope_complete"] and item["extra_count"] > 0
    assert "preview_id" not in item and "assignments" not in item


def test_a_separate_series_is_verified_only_for_the_remaining_ids():
    rows = ("COc1ncc(F)cc1", "Fc1ccccc1", "Clc1ccccc1")
    trial, records = drawing(CORE, rows)
    assert len(trial["auto_ids"]) == 1
    before = deepcopy((trial, records))
    report = recovery_advice("demo", trial, records, eligible=True)
    assert (trial, records) == before
    (result,) = report["options"]
    assert result["kind"] == "series" and result["gained"] == ["M1", "M2"]
    assert result["preserved"] and result["scope_complete"] and result["extra_count"] == 0
    assert result["core"] != trial["core"]
    assert not report.get("preview_id")
    assert not recovery_advice("demo", trial, records, eligible=False)["options"]


@pytest.mark.parametrize("flag", ["protected_ids", "undoable_ids", "excluded_ids", "pins", "positions"])
def test_protected_choice_or_bound_position_suppresses_shadows(flag):
    trial, records = drawing()
    site = suggest_missing_site(trial, records)
    trial[flag] = ["M0"]
    assert not recovery_advice("x", trial, records, eligible=True, proposals=[site])["options"]


def test_unknown_incomplete_stereo_or_failed_verification_cannot_be_improved_by_guessing(monkeypatch):
    trial, records = drawing()
    hint = suggest_missing_site(trial, records)
    assert not recovery_advice("x", trial, records, eligible=True, proposals=[hint], seconds=0)["options"]
    for code in ("stereo_missing", "search_limited", "ownership_pending", "calculation_failed"):
        trial["pending"][0]["code"] = code
        assert not recovery_advice("x", trial, records, eligible=True, proposals=[hint])["options"]
    trial["pending"][0]["code"] = "template_mismatch"
    assert not recovery_advice(
        "x", trial, records, eligible=True, proposals=[dict(hint, recovered_ids=["M1"])]
    )["options"]
    assert not recovery_advice("x", trial, records, eligible=True, proposals=[dict(hint, core="CC")])[
        "options"
    ]


def test_larger_drawing_explains_repeat_misses_without_mutating_or_testing_a_partial_set():
    trial, records = drawing(CORE, ("COc1ncc(F)cc1",) + ("Cc1ccccc1", "Clc1ccccc1") * 18)
    report = recovery_advice("demo", trial, records, eligible=True)
    assert not report["options"] and report["skipped"]
    assert report["scanned"] == 36 and report["frameworks"][0]["first"] == "M1"
    assert len(report["frameworks"][0]["ids"]) == 36
    trial["protected_ids"] = ["M1"]
    report = recovery_advice("demo", trial, records, eligible=True)
    assert "M1" not in report["frameworks"][0]["ids"] and not report["options"]


@pytest.mark.parametrize(
    "reason",
    ["search_limited", "calculation_failed", "ownership_pending", "stereo_conflict", "unknown", None],
)
def test_series_requires_explicit_negative_for_every_previous_row(monkeypatch, reason):
    from markush.substituents.drawing import recovery_advice as recovery

    original = recovery.catalog

    def loop(payload):
        observed = original(payload)
        assert [p["id"] for p in observed["pending"]] == ["M0"]
        if reason is None:
            observed["pending"] = []
        else:
            observed["pending"][0]["code"] = reason
        return observed

    trial, records = drawing(CORE, ("COc1ncc(F)cc1", "Fc1ccccc1", "Clc1ccccc1"))
    monkeypatch.setattr(recovery, "catalog", loop)
    result = recovery_advice("demo", trial, records, eligible=True)
    assert not result["options"] and result.get("skipped")


def test_partial_series_keeps_uncovered_rows_and_never_claims_complete_scope():
    trial, records = drawing(CORE, ("COc1ncc(F)cc1", "Fc1ccccc1", "Clc1ccccc1", "CCNCC"))
    review = recovery_advice("demo", trial, records, eligible=True)
    assert not review["options"] and review.get("skipped")
    assert sum(len(g["ids"]) for g in review["groups"]) == 4


def test_conflicting_stereochemistry_is_separate_from_connectivity():
    result = batch_review(
        [dict(id="M")], matched=[], ambiguous=[], pending=[dict(id="M", code="stereo_conflict")]
    )
    assert result["groups"][0]["kind"] == "stereo" and result["next"] == "verify"
