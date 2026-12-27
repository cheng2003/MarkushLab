"""Only isolated inputs. Matching, existing term evidence and final scope stay distinct."""

from copy import deepcopy
from collections import Counter
import json

import pytest

from markush.agents import ai_preview
from markush.agents.model_policy import effective_deadline
from markush.chemistry import import_csv
from markush.formulas.designs import comparison, proposals
from markush.formulas.designs.candidate_review import candidate_review, grouped_review
from tests.support import workspace_v2
from tests.support.workspace_compare import comparison as setup_comparison

lab = workspace_v2.lab


def partitions(review):
    return {part["kind"]: part["ids"] for part in review["groups"]}


def test_no_positive_for_held_invalid_incomplete_or_only_forward_proof():
    rows = [dict(id=k, problems=["invalid_smiles"] if k == "I" else []) for k in "ABCDEHI"]
    option = dict(
        matched=["A", "H"],
        held=["H"],
        ambiguous=["B"],
        verified=["A", "B", "C", "H"],
        unresolved=[
            dict(id="C", code="ownership_pending"),
            dict(id="D", code="stereo_missing"),
            dict(id="E", code="template_mismatch"),
        ],
    )
    frozen = deepcopy((rows, option))
    review = candidate_review(rows, option, limited=True)
    assert frozen == (rows, option)
    assert partitions(review) == dict(
        matched=["A"],
        protected=["H"],
        ambiguous=["B"],
        unfinished=["C"],
        stereo=["D"],
        mismatch=["E"],
        invalid=["I"],
    )
    assert review["next"] == "retry" and review["limited"] and not review["complete"]
    assert "C" in review["focus"]
    assert "comparison" not in review


def test_same_molecule_different_positions_and_missing_evidence_need_review():
    rows = [dict(id=k, problems=[]) for k in "ABCDEF"]
    before = dict(matched=list("ABCDF"), held=["F"])
    option = dict(matched=list("ABCEF"), ambiguous=["D"], unresolved=[])
    old = {
        "A": ["Cl[*:1]", "F[*:2]"],
        "B": ["C[*:1]"],
        "C": ["F[C@H](Cl)[*:1]"],
        "D": ["Br[*:1]"],
        "F": ["C[*:1]"],
    }
    new = {
        "A": ["Cl[*:2]", "F[*:1]"],
        "B": ["[*:1]C"],
        "C": ["F[C@@H](Cl)[*:1]"],
        "E": ["Br[*:2]"],
        "F": ["N[*:1]"],
    }
    review = candidate_review(rows, option, other=before, reference="上一步", prior=old, fresh=new)
    assert review["comparison"] == dict(
        reference="上一步", gained=["E"], lost=["D"], changed=["A", "C"], unverified=[]
    )
    assert "D" in review["focus"] and "F" not in review["focus"]
    assert "assignments" not in json.dumps(review)
    unknown = candidate_review(rows, option, other=before, reference="上一步", fresh=new)
    assert unknown["comparison"]["unverified"] == ["A", "B", "C"]
    assert not unknown["comparison"]["changed"]


def test_grouped_summary_cannot_promote_repeated_or_unassigned_inputs():
    rows = [dict(id=k, problems=[]) for k in "ABC"]
    groups = [dict(assignments={"A": [], "B": []}), dict(assignments={"B": []})]
    frozen = deepcopy(groups)
    review = grouped_review(rows, groups)
    assert partitions(review) == dict(matched=["A"], ambiguous=["B"], other=["C"])
    assert "分组" in review["summary"] and not review["complete"]
    assert groups == frozen


def test_real_trial_partitions_all_rows_without_sending_or_changing_saved_work(lab, monkeypatch):
    client, root, url, body, _ = setup_comparison(lab)
    monkeypatch.setattr(proposals, "can_advise", lambda _: pytest.fail("not authorized"))
    result = workspace_v2.post(client, url + "/try", json=body)
    best = result["proposals"][0]
    assert best["parent"] and best["review"]["comparison"]["gained"] == ["11", "20"]
    assert partitions(best["review"])["invalid"] == ["40"]
    for proposal in result["proposals"]:
        review = proposal["review"]
        assert review["total"] == 6
        assert Counter(k for part in review["groups"] for k in part["ids"]) == Counter(
            ["1", "10", "11", "20", "30", "40"]
        )
        assert "assignments" not in proposal["group"]
    assert not result["agent"] and not client.get(root).json()["project"]["head_id"]


def test_cancelled_representative_cannot_reach_ranking(lab, monkeypatch):
    client, root, url, body, _ = setup_comparison(lab)
    token = "a" * 32
    workspace_v2.post(client, "/api/ai/previews/" + token + "/cancel")
    monkeypatch.setattr(proposals, "can_advise", lambda _: pytest.fail("cancelled"))
    response = client.post(
        url + "/try", json=dict(body, use_model=True), headers={"X-Markush-Preview": token}
    )
    assert response.status_code == 409 and "停止" in response.text
    assert not client.get(root).json()["project"]["head_id"]


def test_automatic_existing_and_grouped_inputs_keep_invalid_rows_visible():
    records = import_csv((workspace_v2.TABLE + "099,bad\n").encode(), retain_unspecified=True)
    group = dict(core="[*:1]Oc1ccc(F)cc1", name="A", assignments={r["id"]: [] for r in records[:3]})
    candidates = [dict(groups=[group])]
    before = deepcopy(candidates)
    result = comparison.compare_designs(records, candidates, lambda *_: None, goal="single")
    assert result["status"] == "equivalent" and not result["options"]
    assert partitions(result["existing"]["review"]) == dict(matched=["001", "010", "011"], invalid=["099"])
    grouped = comparison.compare_designs(records, candidates, lambda *_: None, goal="series")
    assert partitions(grouped["review"])["invalid"] == ["099"]
    assert candidates == before


def test_automatic_review_recomputes_stale_annotations_without_mutating_previous(monkeypatch):
    rows = import_csv((workspace_v2.TABLE + "100,C1CC1\n").encode(), retain_unspecified=True)
    groups = [
        dict(core="[*:1]Oc1ccc(F)cc1", name="A", assignments={r["id"]: [] for r in rows[:3]}),
        dict(core="C1CC1", name="B", assignments={"100": []}),
    ]
    monkeypatch.setattr(comparison, "propose_total_formula", lambda *a, **kw: dict(status="search_limited"))
    monkeypatch.setattr(comparison, "experiment", lambda *a, **kw: dict(limited=True, proposals=[]))
    result = comparison.compare_designs(rows, [dict(groups=groups)], lambda *_: None, goal="single")
    top = result["options"][0]
    assert top["review"]["limited"] and partitions(top["review"])["mismatch"] == ["100"]
    top["review"] = {"complete": True, "focus": "stale"}
    original = deepcopy(result)
    resumed = comparison.compare_designs(
        rows, [dict(groups=groups)], lambda *_: None, goal="single", extended=True, previous=result
    )
    assert original == result and resumed["options"][0]["rank"] == top["rank"]
    updated = resumed["options"][0]["review"]
    assert updated["limited"] and not updated["complete"] and updated.get("focus") != "stale"


def test_rank_rounds_share_a_deadline_and_do_not_forward_local_review(monkeypatch):
    from markush.agents.representative_advice import bounded_ranking

    seen = []

    def rank(options, before_send):
        assert before_send() and all("review" not in o for o in options)
        seen.append(effective_deadline())
        return dict(action="local", reason="核对", next=None)

    choose = bounded_ranking(rank, lambda: True, rounds=2)
    assert choose([{}])["action"] == choose([{}])["action"] == "local"
    assert seen[0] is not None and len(set(seen)) == 1
    assert "warning" in choose([{}]) and len(seen) == 2
    assert effective_deadline() is None
    with (
        pytest.raises(ai_preview.PreviewCancelled),
        ai_preview.bind(ai_preview.Preview(disconnected=lambda: True)),
    ):
        bounded_ranking(rank, lambda: True, rounds=2)([{}])
    assert len(seen) == 2


def test_revocation_and_expiry_discard_late_choices_and_stop_all_followups():
    from markush.agents.representative_advice import bounded_ranking

    for revoke in (True, False):
        now, enabled, calls = [10], [True], []

        def lose_access(_options, current):
            assert current()
            calls.append(1)
            if revoke:
                enabled[0] = False
            else:
                now[0] += 1000
            return dict(action="local", reason="late", next=None)

        choose = bounded_ranking(lose_access, lambda: enabled[0], rounds=3, clock=lambda: now[0])
        assert "warning" in choose([])
        enabled[0] = True
        assert "warning" in choose([]) and len(calls) == 1
        assert effective_deadline() is None
