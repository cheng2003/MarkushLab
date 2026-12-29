"""Independent synthetic first-drawing repairs with known inputs and counterexamples."""

from copy import deepcopy

import pytest

from markush.infrastructure.ai_preview import PreviewCancelled
from markush.substituents.drawing import repair_tools as tools
from tests.support.missing_site import drawing


ATOM = ("CCOc1cc(F)c([*:2])cc1", ("CCOc1cc(F)c(Cl)cc1", "CCOc1nc(F)c(Br)cc1"))
SITE = ("N#Cc1nc([*:2])ccc1", ("N#Cc1nc(F)ccc1", "N#Cc1nc(Br)ccc1Cl"))
LENGTH = (
    "N#Cc1c(F)ccc(OCCNc2cc(Cl)cc([*:7])c2)c1",
    ("N#Cc1c(F)ccc(OCCNc2cc(Cl)cc(F)c2)c1", "N#Cc1c(F)ccc(OCCCNc2cc(Cl)cc(Br)c2)c1"),
)


@pytest.mark.parametrize("action,case", [("atom", ATOM), ("site", SITE), ("length", LENGTH)])
def test_replay_original_then_proposal_against_all_rows(action, case):
    trial, rows = drawing(*case)
    saved = deepcopy((trial, rows))
    [option] = tools.repair_options(trial, rows, actions=(action,))
    assert (trial, rows) == saved
    assert option["action"] == action and option["core"] != trial["core"]
    assert option["label"] and option["reason"]
    assert (option["before"], option["after"]) == (1, 2)
    assert option["gained"] == ["M1"] and option["matched"] == ["M0", "M1"]
    assert option["preserved"] and option["lost"] == option["changed"] == option["pending"] == []
    [unmatched] = option["before_pending"]
    assert unmatched["id"] == "M1" and unmatched["code"] == "template_mismatch" and unmatched["reason"]
    # Two independent binary choices give four possible combinations. Two were supplied.
    assert option["before_extras"] is None and option["scope_complete"] and option["extra_count"] == 2
    if action == "atom":
        assert option["x_sites"] == 1 and option["atom_choices"] == {"X1": ["CH", "N"]}
    elif action == "site":
        assert "[*:1]" in option["core"] and "[*:2]" in option["core"]
    else:
        assert "[*:7]" in option["core"] and option["x_sites"] == 0


def test_remaining_misses_and_repeated_structures_are_distinct_ids():
    trial, rows = drawing(ATOM[0], (*ATOM[1], "CCCC", ATOM[1][1]))
    [option] = tools.repair_options(trial, rows)
    assert option["gained"] == ["M1", "M3"] and option["before"] == 1 and option["after"] == 3
    [pending] = option["pending"]
    assert pending["id"] == "M2" and pending["reason"] and pending["code"] == "template_mismatch"
    assert option["extra_count"] is None and not option["scope_complete"]


@pytest.mark.parametrize("order", [("site", "atom"), ("atom", "site")])
def test_each_local_edit_is_replayed_separately_in_requested_tool_order(order):
    trial, rows = drawing(ATOM[0], (*ATOM[1], "CCOc1cc(F)c(Br)cc1Cl"))
    options = tools.repair_options(trial, rows, actions=order)
    assert [o["action"] for o in options] == list(order)
    for option in options:
        recovered, pending = ("M1", "M2") if option["action"] == "atom" else ("M2", "M1")
        assert option["gained"] == [recovered] and [p["id"] for p in option["pending"]] == [pending]
        assert option["before"] == 1 and option["after"] == 2
        assert "仍有 1 条" in option["reason"] and option["before_pending"] == [
            {key: p[key] for key in ("id", "code", "reason")} for p in trial["pending"]
        ]


def test_discovery_limits_do_not_limit_the_ids_checked():
    trial, rows = drawing(SITE[0], SITE[1] * 129)
    [option] = tools.repair_options(trial, rows, actions=("site",), seconds=60)
    assert option["after"] == len(rows) and option["before"] == 129
    assert set(option["gained"]) == {row["id"] for row in rows[1::2]}
    assert option["extra_count"] is None and not option["scope_complete"]


def test_only_selected_tools_and_first_unedited_unambiguous_trial():
    trial, rows = drawing(*ATOM)
    for actions in [(), ("length",), ("site",), ("other",)]:
        assert not tools.repair_options(trial, rows, actions=actions)
    for field in (
        "manual_ids",
        "protected_ids",
        "undoable_ids",
        "positions",
        "pins",
        "x_sites",
        "fragment_locks",
        "locked_ids",
        "instruction",
        "families",
        "excluded_ids",
        "selections",
        "previous_batch_ids",
    ):
        assert not tools.repair_options(dict(trial, **{field: ["M0"]}), rows)
    assert not tools.repair_options(trial, rows, previous={"groups": []})
    assert not tools.repair_options(trial, rows + rows)
    assert not tools.repair_options(trial, rows[:1])
    assert not tools.repair_options(dict(trial, auto={"M0": ["Br[*:2]"]}), rows)
    assert not tools.repair_options(trial, [dict(rows[0], raw="CO"), rows[1]])
    assert not tools.repair_options(trial, [dict(rows[0], warnings=["review"]), rows[1]])
    assert not tools.repair_options(*drawing(ATOM[0], (*ATOM[1], "C[C@H](F)Br")))
    assert not tools.repair_options(*drawing("COc1ccc([*:5])cc1", ("COc1ccc(F)cc1", "COc1ncc(Br)cc1")))
    assert not tools.repair_options(*drawing(ATOM[0], (ATOM[1][0],)))


def test_identical_terms_with_different_source_ownership_are_not_preserved(monkeypatch):
    trial, rows = drawing(*ATOM)
    trace = tools.input_assignment_trace
    checked = []

    def displaced(row, rules):
        result = trace(row, rules)
        if row["id"] == "M0" and rules["groups"][0]["core"] != trial["core"]:
            checked.append(row["id"])
            for entry in result["assignments"][0]["terms"]:
                if entry["slots"] == ["R2"]:
                    entry["atom_indices"] = (0,)
        return result

    monkeypatch.setattr(tools, "input_assignment_trace", displaced)
    assert not tools.repair_options(trial, rows)
    assert checked


def test_late_or_failed_checks_do_not_grant_success_or_hide_cancellation(monkeypatch):
    trial, rows = drawing(*ATOM)
    assert not tools.repair_options(trial, rows, seconds=0)
    now = [1]
    monkeypatch.setattr(tools, "monotonic", lambda: now[0])

    def late(records, group, terms):
        if len(terms) == len(records):
            now[0] += 100
            return 2
        return None

    monkeypatch.setattr(tools, "preview_extras", late)
    assert not tools.repair_options(trial, rows)

    def fail(*args, **kwargs):
        raise RuntimeError("synthetic failure")

    monkeypatch.setattr(tools, "catalog", fail)
    assert not tools.repair_options(trial, rows)

    def cancel(*args, **kwargs):
        raise PreviewCancelled()

    monkeypatch.setattr(tools, "catalog", cancel)
    with pytest.raises(PreviewCancelled):
        tools.repair_options(trial, rows)


MIXED = "CCOc1cc(F)c(COc2c(F)cc(OCC)cc2)cc1"
THIRD_PLACEMENT = "CCOc1cc(F)c(N(COc2c(F)cc(OCC)cc2)COc2c(F)nc(OCC)cc2)cc1"


def test_unchanged_ambiguous_options_still_need_a_manual_choice():
    trial, rows = drawing(ATOM[0], (*ATOM[1], MIXED, MIXED))
    assert trial["auto_ids"] == ["M0"] and trial["families"][0]["ids"] == ["M2", "M3"]
    assert len(trial["families"][0]["options"]) == 2
    original = deepcopy(trial)
    [option] = tools.repair_options(trial, rows)
    assert original == trial
    assert option["matched"] == ["M0", "M1"] and option["gained"] == ["M1"]
    assert option["before"] == 1 and option["after"] == 2 and option["preserved"]
    assert {p["id"] for p in option["before_pending"]} == {"M1", "M2", "M3"}
    assert {p["id"] for p in option["pending"]} == {"M2", "M3"}
    assert all(p["code"] == "ambiguous_assignment" and "待选" in p["reason"] for p in option["pending"])
    assert not option["scope_complete"] and option["extra_count"] is None
    assert "仍有 2 条" in option["reason"]
    trial["families"][0]["options"][0]["suggested_ids"] = ["M2"]
    assert not tools.repair_options(trial, rows)


def test_extra_alternative_blocks_an_otherwise_successful_change():
    trial, rows = drawing(ATOM[0], (*ATOM[1], THIRD_PLACEMENT))
    assert len(trial["families"][0]["options"]) == 2
    [atom] = tools.repair_options(*drawing(*ATOM))
    formula = {k: atom[k] for k in ("core", "x_sites", "atom_choices")}
    after = tools.catalog(dict(records=rows, formula=formula, protected=[], history={}))
    assert after["auto_ids"] == ["M0", "M1"] and len(after["families"][0]["options"]) == 3
    assert not tools.repair_options(trial, rows)


def test_displaced_ambiguous_option_is_never_retained(monkeypatch):
    trial, rows = drawing(ATOM[0], (*ATOM[1], MIXED))
    trace = tools.input_assignment_trace
    checked = []

    def displaced(row, rules):
        result = trace(row, rules)
        if row["id"] == "M2" and rules["groups"][0]["core"] != trial["core"]:
            checked.append(row["id"])
            for entry in result["assignments"][0]["terms"]:
                if entry["slots"] == ["R2"]:
                    entry["attachment_atoms"] = (1,)
        return result

    monkeypatch.setattr(tools, "input_assignment_trace", displaced)
    assert not tools.repair_options(trial, rows)
    assert checked
