"""Automatic comparison should expose useful alternatives without changing an explicit drawing."""

from copy import deepcopy

from markush.chemistry import import_csv
from markush.formulas.designs import comparison as design
from markush.formulas.designs.preview_scope import preview_extras
from markush.formulas.designs.runs import ALGORITHM, identities


def candidate(verified, matched, unresolved, ambiguous=()):
    return dict(
        verified=list(verified),
        matched=list(matched),
        unresolved=[dict(id=i, code="ownership_pending") for i in unresolved],
        ambiguous=list(ambiguous),
        rings=1,
        fixed=6,
        variables=1,
        group={},
    )


def test_forward_only_proof_never_hides_a_useful_checked_cut():
    witness = candidate("abcd", "", "abcd")
    partial = candidate("abc", "abc", "")
    ambiguous = candidate("abcd", "abc", "", "d")
    full = candidate("abcd", "abcd", "")
    assert (
        design.rank_option(full, 4)
        < design.rank_option(ambiguous, 4)
        < design.rank_option(partial, 4)
        < design.rank_option(witness, 4)
    )
    assert design.rank_option(witness, 4)[0] == 3


def test_representative_search_gets_one_local_pass_after_broad_search_stops(monkeypatch):
    rows = import_csv(
        b"ID,SMILES\na,COc1ccc(F)cc1\nb,CCOc1ccc(F)cc1\nc,CCCOc1ccc(F)cc1\nd,bad\n", retain_unspecified=True
    )
    groups = [
        dict(name="A", core="COc1ccc([*:1])cc1", assignments={"a": ["F[*:1]"]}),
        dict(name="B", core="CCOc1ccc([*:1])cc1", assignments={"b": ["F[*:1]"]}),
    ]
    now = [0]
    calls = []

    def exhausted(*args, **kw):
        now[0] = 200
        return dict(status="search_limited")

    def experiment(records, body, view, mols, maps, before_send, *, budget, **kw):
        assert not body.use_model and not before_send()
        calls.append(budget)
        if not budget:
            return dict(proposals=[], limited=True)
        group = dict(core="[*:1]Oc1ccc(F)cc1", x_sites=0, atom_choices=None)
        summary, assignments, _ = design.evaluate(group, records)
        if "capture" in kw:
            kw["capture"]["sample"] = assignments
        return dict(proposals=[dict(**summary, group=group, reason="test", id="sample")], limited=False)

    monkeypatch.setattr(design, "monotonic", lambda: now[0])
    monkeypatch.setattr(design, "propose_total_formula", exhausted)
    monkeypatch.setattr(design, "experiment", experiment)
    monkeypatch.setattr(design, "align", lambda *a: (dict(basis="a" * 64, message=""), None, None))
    monkeypatch.setattr(design, "recommend", lambda records, n: records)
    inputs = [dict(groups=groups)]
    copy = deepcopy(inputs)
    result = design.compare_designs(rows, inputs, lambda *a: None)
    assert len(calls) == 1 and 0 < calls[0] <= 8
    assert result["limited"] and result["status"] == "found"
    top = result["options"][0]
    assert set(top["matched"]) == set("abc")
    assert top["source"] == "representatives"
    assert top["review"]["comparison"]["unverified"] == []
    assert "assignments" not in top["group"]
    assert result["workload"]["series"] == 2
    assert result["workload"]["valid"] == 3
    assert result["workload"]["remaining"] == 0
    assert design.compare_designs(rows, inputs, lambda *a: None, goal="series")["options"] == []
    assert inputs == copy and len(calls) == 1


def test_previous_design_jobs_can_be_reopened_but_not_reused_for_new_search():
    versions = [meta["algorithm"] for _, meta in identities("test", []).values() if meta]
    assert ALGORITHM > 9 and versions.count(9) == 4 and versions.count(ALGORITHM) == 4


def test_unrestricted_scope_check_counts_extra_without_claiming_approval():
    rows = import_csv(b"ID,SMILES\na,Fc1ccc(Cl)cc1\nb,Brc1ccc(I)cc1\n", retain_unspecified=True)
    group = dict(core="[*:1]c1ccc([*:2])cc1", x_sites=0, atom_choices=None)
    terms = {"a": ["F[*:1]", "Cl[*:2]"], "b": ["Br[*:1]", "I[*:2]"]}
    scope = preview_extras(rows, group, terms)
    assert scope == 2
    assert preview_extras(rows, group, {"a": terms["a"]}) is None
    assert preview_extras(rows, group, terms, limit=2) is None
    assert preview_extras(rows, group, None) is None
    assert preview_extras(rows, group, {**terms, "a": terms["b"]}) is None


def test_continuation_preserves_full_forward_proof_without_assigning_unfinished_rows(monkeypatch):
    rows = import_csv(b"ID,SMILES\na,Fc1ccc(Cl)cc1\nb,Fc1ccc(Br)cc1\nc,Fc1ccc(I)cc1\n")
    group = dict(
        core="Fc1ccc([*:1])cc1", name="g", assignments={"a": ["Cl[*:1]"], "b": ["Br[*:1]"], "c": ["I[*:1]"]}
    )
    inputs = [dict(groups=[group, dict(core="CC", name="h", assignments={})])]
    result = dict(status="found", group=group, check=dict(verified=3, missing=[], extra=[]))
    monkeypatch.setattr(design, "propose_total_formula", lambda *a, **kw: result)
    monkeypatch.setattr(design, "experiment", lambda *a, **kw: dict(limited=False, proposals=[]))
    matched = ["a"]

    def limited(*a, **kw):
        return (
            dict(
                verified=matched[:],
                matched=matched[:],
                ambiguous=[],
                unresolved=[
                    dict(id=k, code="search_limited", reason="timeout")
                    for k in group["assignments"]
                    if k not in matched
                ],
            ),
            {k: group["assignments"][k] for k in matched},
            {},
        )

    monkeypatch.setattr(design, "evaluate", limited)
    prior = design.compare_designs(rows, inputs, lambda *_: None)
    saved = deepcopy(prior)
    result = dict(status="search_limited")
    for extend in [False, True]:
        if extend:
            matched.append("b")
        shelf = design.compare_designs(rows, inputs, lambda *_: None, goal="single", previous=prior)
        top = shelf["options"][0]
        assert top["verified"] == ["a", "b", "c"]
        assert top["matched"] == matched
        assert all(p["code"] == "ownership_pending" for p in top["unresolved"])
        assert shelf["workload"]["remaining"] == 3 - len(matched)
        assert prior == saved


def test_certainty_breaks_partial_ties_without_discarding_a_full_checked_formula():
    broad = candidate("abcde", "a", "", "bcde")
    ready = candidate("abc", "abc", "")
    assert design.rank_option(ready, 6) > design.rank_option(broad, 6)
    ids = [str(i) for i in range(60)]
    broad = candidate(ids, ids[:1], [], ids[1:])
    small = candidate(ids[:31], ids[:31], [])
    ready = candidate(ids[:32], ids[:32], [])
    assert design.rank_option(small, 64) > design.rank_option(broad, 64)
    assert design.rank_option(ready, 64) < design.rank_option(broad, 64)
    assert design.rank_option(ready, 60) > design.rank_option(broad, 60)


def test_forward_witness_cannot_turn_empty_inverse_options_into_a_choice(monkeypatch):
    rows = import_csv(b"ID,SMILES\na,Fc1ccc(Cl)cc1\nb,Fc1ccc(Br)cc1\nc,Fc1ccc(I)cc1\n")
    group = dict(
        core="Fc1ccc([*:1])cc1",
        name="first",
        assignments={"a": ["Cl[*:1]"], "b": ["Br[*:1]"], "c": ["I[*:1]"]},
    )
    others = dict(core="CC", name="fixed", assignments={})
    monkeypatch.setattr(
        design, "propose_total_formula", lambda *a, **kw: dict(group=group, check=dict(verified=3))
    )
    monkeypatch.setattr(design, "experiment", lambda *a, **kw: dict(proposals=[], limited=False))

    def pending(*a, **kw):
        return dict(verified=["a", "c"], matched=["a"], ambiguous=["b", "c"], unresolved=[]), {}, {}

    monkeypatch.setattr(design, "evaluate", pending)
    result = design.compare_designs(rows, [dict(groups=[group, others])], lambda *_: None)
    option = result["options"][0]
    assert option["verified"] == list("abc") and option["matched"] == ["a"]
    assert option["ambiguous"] == ["c"]
    assert [(p["id"], p["code"]) for p in option["unresolved"]] == [("b", "ownership_pending")]
    assert result["status"] == "partial"


def test_late_proof_rechecks_the_old_rank_and_empty_options(monkeypatch):
    rows = import_csv(b"ID,SMILES\na,Fc1ccc(Cl)cc1\nb,Fc1ccc(Br)cc1\nc,Fc1ccc(I)cc1\n")
    group = dict(
        core="Fc1ccc([*:1])cc1",
        name="first",
        assignments={"a": ["Cl[*:1]"], "b": ["Br[*:1]"], "c": ["I[*:1]"]},
    )
    inputs = [dict(groups=[group, dict(core="CC", name="fixed", assignments={})])]
    result = dict(status="search_limited")
    monkeypatch.setattr(design, "propose_total_formula", lambda *a, **kw: result)
    monkeypatch.setattr(design, "experiment", lambda *a, **kw: dict(proposals=[], limited=False))
    current = ["a"]

    def pending(*a, **kw):
        return dict(verified=current[:], matched=["a"], ambiguous=["b", "c"], unresolved=[]), {}, {}

    monkeypatch.setattr(design, "evaluate", pending)
    prior = design.compare_designs(rows, inputs, lambda *_: None)
    snapshot = deepcopy(prior)
    result = dict(group=group, check=dict(verified=3))
    for with_option in (False, True):
        if with_option:
            current.append("c")
        out = design.compare_designs(rows, inputs, lambda *_: None, goal="single", previous=prior)
        best = out["options"][0]
        assert best["matched"] == ["a"] and best["verified"] == list("abc")
        assert out["status"] == "partial"
        assert best["ambiguous"] == current[1:]
        assert [p["id"] for p in best["unresolved"]] == (["b"] if with_option else ["b", "c"])
        assert all(p["code"] == "ownership_pending" for p in best["unresolved"])
        assert prior == snapshot
    current[:] = ["a"]
    other = design.compare_designs(rows, inputs, lambda *_: None, goal="single", previous=out)
    assert other["options"][0]["ambiguous"] == ["c"]
    assert [p["id"] for p in other["options"][0]["unresolved"]] == ["b"]
