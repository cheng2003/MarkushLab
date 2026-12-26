"""Local-only assessment of generated candidate alternatives."""

from copy import deepcopy

import pytest

from markush.candidate_comparison import DEMO_CSV, assess_candidates
from markush.chemistry import import_csv, labels, molecule, propose, rebuild
from markush.work import calculate


def _demo_pair():
    rows = import_csv(DEMO_CSV)
    candidate, = propose(rows)
    assert candidate["alternatives"]
    return rows, candidate


def _calculate_with_written_limits(records, rules, prior, progress):
    rules["write_combination_limits"] = True
    return calculate(records, rules, prior, progress)


def _extra_combo(group, rows):
    core = group["core"]
    sites = labels(molecule(core))
    input_products = {row["key"] for row in rows}
    source_combos = list(group["assignments"].values())
    if group.get("combinations") is not None:
        source_combos.extend(group["combinations"])
    rejected = []
    for parts in source_combos:
        for index, fragment in enumerate(parts):
            for site in sites:
                marker = f"[*:{site}]"
                if marker not in fragment:
                    continue
                for replacement in (f"N{marker}", f"O{marker}", f"Cl{marker}", f"CC{marker}", f"F{marker}"):
                    combo = list(parts)
                    combo[index] = replacement
                    try:
                        product = rebuild(core, combo)
                    except ValueError as error:
                        rejected.append((replacement, str(error)))
                        continue
                    if product not in input_products:
                        return combo
    pytest.fail(f"No distinct product for {core}, tried sites {sites}, failures {rejected}")


def test_fixed_extra_combo_and_forbidden_candidate(monkeypatch):
    group = dict(core="C[*:1]", assignments={"A": ["F[*:1]"]})
    rows = [{"key": "CF"}]
    assert _extra_combo(group, rows) == ["N[*:1]"]
    assert rebuild("C[*:1]", ["N[*:1]"]) == "CN"
    with pytest.raises(ValueError):
        rebuild("C[*:1]", ["N[*:2]"])

    def reject(*args):
        raise ValueError("synthetic rejection")

    monkeypatch.setitem(globals(), "rebuild", reject)
    with pytest.raises(pytest.fail.Exception, match="synthetic rejection"):
        _extra_combo(group, rows)


def _set_combinations(option, rows, *, expanded):
    option = deepcopy(option)
    for group in option["groups"]:
        combos = list(group["assignments"].values())
        if expanded:
            combos.append(_extra_combo(group, rows))
        group["combinations"] = combos
    return option


def test_assessment_reports_expanded_options_without_reordering_or_rewriting_groups():
    rows, proposed = _demo_pair()
    candidate = deepcopy(proposed)
    candidate["alternatives"] = [deepcopy(option) for option in candidate["alternatives"]]
    option_ids = [candidate["id"], *(item["id"] for item in candidate["alternatives"])]
    candidate = _set_combinations(candidate, rows, expanded=True)
    candidate["alternatives"] = [
        _set_combinations(item, rows, expanded=True) for item in candidate["alternatives"]
    ]
    groups_before = [deepcopy(candidate["groups"]), *(deepcopy(item["groups"]) for item in candidate["alternatives"])]

    assess_candidates(rows, [candidate], _calculate_with_written_limits)

    options = [candidate, *candidate["alternatives"]]
    assert [item["id"] for item in options] == option_ids
    assert [item["groups"] for item in options] == groups_before
    assert all(item["assessment"]["status"] == "expanded" for item in options)


def test_wrong_assignment_and_incomplete_candidate_are_not_verified():
    rows, proposed = _demo_pair()
    wrong = _set_combinations(proposed, rows, expanded=False)
    assignment = wrong["groups"][0]["assignments"]
    ids = list(assignment)
    assert len(ids) >= 2
    assignment[ids[0]] = list(assignment[ids[1]])

    partial = _set_combinations(proposed, rows, expanded=False)
    partial["groups"][0]["assignments"].pop(partial["input_ids"][-1])

    assess_candidates(rows, [wrong, partial], _calculate_with_written_limits)

    assert wrong["assessment"]["status"] == "needs_correction"
    assert partial["assessment"]["status"] == "unavailable"


def test_verified_candidate_ranks_ahead_of_expanded_candidate():
    rows, proposed = _demo_pair()
    verified = _set_combinations(proposed, rows, expanded=False)
    expanded = _set_combinations(proposed["alternatives"][0], rows, expanded=True)
    verified["alternatives"] = [expanded]

    assess_candidates(rows, [verified], _calculate_with_written_limits)

    assert verified["assessment"]["status"] == "verified"
    assert expanded["assessment"]["status"] == "expanded"
    assert verified["assessment"]["rank"] < expanded["assessment"]["rank"]
