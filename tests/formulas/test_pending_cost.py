"""Known cuts of independent synthetic inputs. No production molecules or timed searches."""

from copy import deepcopy

import pytest

from markush.agents.ai_preview import Preview, PreviewCancelled, bind
from markush.formulas.designs import comparison, proposals
from tests.support.single_formula_review import samples


CENTRAL = "[*:1]c1ccc([*:2])cc1"
OUTER = "[*:1]C1CCC([*:2])CC1"


def compare(monkeypatch, rows, *cores, previous=None):
    # Freeze only the set of candidate drawings. Matching, evidence, ranking and
    # shortlist selection must use the actual batch code, including on resume.
    supplied = dict(group=dict(core=cores[0]), designs=[dict(groups=[dict(core=c)]) for c in cores[1:]])
    monkeypatch.setattr(comparison, "propose_total_formula", lambda *a, **kw: supplied)
    monkeypatch.setattr(comparison, "experiment", lambda *a, **kw: dict(limited=False, proposals=[]))
    return comparison.compare_designs(rows, [], lambda *_: None, goal="single", previous=previous)


@pytest.mark.parametrize("reverse", [False, True])
def test_equal_size_cores_differ_in_pending_burden_without_setting_a_direction(monkeypatch, reverse):
    # Two equivalent-size rings. At the outer ring, one side retains 1 + 6 + 7
    # heavy atoms. At the central ring, the longest side has 1 + 6 + 1.
    rows = samples("FC1CCC(Cc2ccc(CCCCCCC)cc2)CC1", "ClC1CCC(Cc2ccc(CCCCC)cc2)CC1")
    cores = [OUTER, CENTRAL]
    if reverse:
        rows.reverse()
        cores.reverse()
    result = compare(monkeypatch, rows, *cores)
    assert result["status"] == "ambiguous"
    best, other = result["options"]
    assert best["group"]["core"] == CENTRAL
    assert best["rank"] < other["rank"]
    assert [item["rank"][5] for item in (best, other)] == [8, 14]
    for item in (best, other):
        assert len(item["rank"]) == 14
        assert item["verified"] == item["ambiguous"] == [row["id"] for row in rows]
        assert item["outside_max"] == 15 and item["outside_mean"] == 14
        assert not item["matched"] and item["fragments"]["rows"] == item["fragments"]["largest"] == 0
    snapshot = deepcopy(result)
    resumed = compare(monkeypatch, rows, *reversed(cores), previous=result)
    assert result == snapshot
    assert [item["rank"] for item in resumed["options"]] == [best["rank"], other["rank"]]


def test_only_checked_rows_contribute_and_repeated_choices_are_deduplicated(monkeypatch):
    rows = samples("Fc1ccc(F)cc1", "CCCCc1ccc(F)cc1", "NCCCCCCCCCC", "CCCCc1ccc(F)cc1")
    (item,) = compare(monkeypatch, rows, CENTRAL)["options"]
    assert item["matched"] == ["a0"]
    assert item["verified"] == ["a0", "a1", "a3"] and item["ambiguous"] == ["a1", "a3"]
    assert item["fragments"]["rows"] == item["fragments"]["largest"] == 1
    # Each site can show one F and one butyl group, including the two mirrored choices.
    assert item["rank"][5:8] == [4, 10, 2]
    assert item["outside_max"] == 5 and item["outside_mean"] == 4


@pytest.mark.parametrize("code", ["search_limited", "calculation_failed", "ambiguous_assignment"])
def test_incomplete_menu_keeps_reconstruction_without_measuring_partial_cost(monkeypatch, code):
    rows = samples("CCCCc1ccc(F)cc1", "CCc1ccc(Cl)cc1", "Ic1ccc(I)cc1")
    issue = dict(code=code, reason="unfinished", options=[["CCCC[*:1]", "F[*:2]"]], candidates_truncated=True)
    complete = dict(code="ambiguous_assignment", options=[["CC[*:1]", "Cl[*:2]"], ["Cl[*:1]", "CC[*:2]"]])
    choices = {"a0": issue, "a1": complete}
    assigned = {"a2": ["I[*:1]", "I[*:2]"]}
    monkeypatch.setattr(proposals, "solve_rows", lambda *a, **kw: (assigned, choices))
    item, auto, waiting = proposals.evaluate(dict(core=CENTRAL), rows, unbound=False)
    assert item["verified"] == ["a0", "a1", "a2"] and item["matched"] == ["a2"]
    assert not item.get("review_cost") and item["fragments"]["largest"] == 1
    assert auto == assigned and waiting == choices
    rank = comparison.rank_option(dict(item, group={}, rings=1, fixed=6, variables=2), 3)
    assert rank[5] > 4
    if code in ("search_limited", "calculation_failed"):
        assert rank[0] == 2


def test_full_ready_remains_first_and_one_more_informative_complete_cut_survives(monkeypatch):
    rows = samples("N#CCOc1ccc(CCCCCCC)cc1", "N#CCOc1ccc(CCCCC)cc1", "N#CCOc1ccc(CCCC)cc1")
    options = compare(monkeypatch, rows, "N#C[*:1]", "N#CC[*:1]", "N#CCO[*:1]", CENTRAL)["options"]
    assert len(options) == 3
    first, _, alternative = options
    assert first["group"]["core"] == "N#CCO[*:1]" and len(first["matched"]) == 3
    assert alternative["group"]["core"] == CENTRAL
    assert len(alternative["ambiguous"]) == 3 and not alternative["matched"]
    assert alternative["rank"][5] < first["rank"][5] and alternative["fixed"] > first["fixed"]


@pytest.mark.parametrize("failure", ["too_many_terms", "cannot_measure"])
def test_unavailable_review_cost_neither_blocks_a_verified_choice_nor_beats_a_measured_one(
    monkeypatch, failure
):
    rows = samples("Fc1ccc(Cl)cc1", "Fc1ccc(Br)cc1")
    (known,) = compare(monkeypatch, rows, CENTRAL)["options"]
    if failure == "too_many_terms":
        monkeypatch.setattr(proposals, "MAX_REVIEW_TERMS", 1)
    else:
        original = proposals.fragment_profile

        def unavailable(assignments):
            if assignments:
                raise ValueError("injected menu profiling failure")
            return original(assignments)

        monkeypatch.setattr(proposals, "fragment_profile", unavailable)
    (unknown,) = compare(monkeypatch, rows, CENTRAL)["options"]
    assert not unknown.get("review_cost")
    assert unknown["verified"] == known["verified"] == ["a0", "a1"]
    assert unknown["matched"] == known["matched"] == []
    assert known["rank"] < unknown["rank"]


def test_review_cost_honors_cancellation():
    preview = Preview()
    with bind(preview):
        preview.stopped.set()
        with pytest.raises(PreviewCancelled):
            proposals._review_cost({}, [[["F[*:1]", "Cl[*:2]"]]])


@pytest.mark.parametrize(
    ("narrow", "side", "outlier"),
    [
        ("O=C(N)[*:1]", ["N#CCC(=O)N", "N#CCCC(=O)N", "N#CCCCC(=O)N", "N#CCCCCC(=O)N"], "CC(=O)N"),
        ("[*:1]COc1ccc([*:2])cc1", ["N#CCOC", "N#CCC", "N#CCN", "N#CCF"], "ClCOc1ccc(F)cc1"),
    ],
)
@pytest.mark.parametrize("extra", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
def test_partial_subset_keeps_unique_rows(monkeypatch, narrow, side, outlier, extra, reverse):
    # The narrow drawing is a subset of the main one or covers exactly
    # the same rows as the larger drawing. An outlier makes it essential.
    rows = samples(
        "N#CCOc1ccc(F)cc1",
        "N#CCOc1ccc(Cl)cc1",
        "N#CCOc1ccc(Br)cc1",
        *side,
        "O=C(O)C",
        "O=C(O)CC",
        *([outlier] if extra else []),
    )
    main = "N#C[*:1]"
    larger = "N#CCOc1ccc([*:1])cc1"
    acid = "O=C(O)[*:1]"
    cores = [main, larger, narrow, acid]
    if reverse:
        cores.reverse()
        rows.reverse()
    options = compare(monkeypatch, rows, *cores)["options"]
    assert options[0]["group"]["core"] == main
    assert {o["group"]["core"] for o in options} == {main, larger, narrow if extra else acid}
    assert len(options[0]["matched"]) == 7
    assert len({k for o in options for k in o["matched"]}) == (8 if extra else 9)
