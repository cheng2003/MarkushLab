"""Old cuts, exclusions and paired terminal sites must survive a second search."""
import pytest

from markush.chemistry import rebuild
from markush.contracts import DrawingPreview
from markush.substituents.drawing.catalog import catalog, drawing_key, resolve_choices
from markush.substituents.matching.candidates import solve_rows
from markush.substituents.matching.site_equivalence import collapse
from markush.revisions.mutations import combo_key
from tests.support.bridge_assignments_and_growth import example
from tests.support.fragment_networks import dataset
from tests.support.review_examples import series


def seven(tail="C#N", value="C#N"):
    core, (row,) = series("7")
    return dataset(core[:-3] + tail, [row[:-3] + value])


def test_exclusion_retains_proven_menu_and_cannot_implicitly_apply():
    data = seven()
    data["history"] = {"001": dict(drawing=drawing_key(data["formula"]), excluded=True)}
    trial = catalog(data)
    assert trial["excluded_ids"] == ["001"] and not trial["pending"]
    preview = DrawingPreview(job_id="job", expected_head=None)
    assert not resolve_choices(trial, preview)[0]
    assert not trial["undoable_ids"]


@pytest.mark.parametrize("n", [0, 1, 2])
def test_chain_expansion_keeps_only_proven_local_permutations(n):
    data = seven("[C0-C2]C#N", "C"*n + "C#N")
    result = catalog(data)
    assert not result["pending"] and not result["families"]
    parts = result["auto"]["001"]
    assert rebuild(data["formula"]["core"], parts) == data["records"][0]["key"]
    for i in range(7):
        assert f"Cl[*:{2*i+1}]" in parts and f"F[*:{2*i+2}]" in parts


def test_recover_all_observed_three_segment_cuts_and_refuse_tampering():
    data = seven("c1cc([*:20][*:21][*:22])ccc1Cl", "c1cc(OCCNC)ccc1Cl")
    trial = catalog(dict(data, check_cut_preference=True))
    choices = {combo_key(opt["assignments"]["001"]) for family in trial["families"] for opt in family["options"]}
    assert len(choices) == 9

    def reopen(saved):
        history = {"001": dict(drawing=drawing_key(data["formula"]), chosen=list(saved))}
        return catalog(dict(data, history=history, expected_head="prior", matching_assignments={"001": saved}))

    for saved in sorted(choices):
        again = reopen(saved)
        assert not again["pending"] and again["undoable_ids"] == ["001"]
        assert any(combo_key(opt["assignments"]["001"]) == saved for f in again["families"] for opt in f["options"])
    bad = tuple("R22=Br[*:16]" if v.startswith("R22=") else v for v in saved)
    rejected = reopen(bad)
    assert rejected["pending"][0]["code"] == "prior_unresolved" and not rejected["auto"]


@pytest.mark.parametrize("source, first, fourth", [
    ("NC1(Cl)CC(F)(Br)CC1", "Cl", "Br"),
    ("NC1CC(F)CC1", "[H]", "[H]"),
])
def test_bridge_assigns_smaller_group_to_first_interchangeable_site(source, first, fourth):
    group, rows = example(source)
    auto, pending = solve_rows(group, rows)
    assert len(pending["A"]["options"]) == 4
    collapse(group, rows, auto, pending)
    assert f"{first}[*:1]" in auto["A"] and f"{fourth}[*:4]" in auto["A"]
    assert rebuild(group["core"], auto["A"]) == rows[0]["key"]
