"""A fresh bounded pass can recover a timed partial result with a forward-only drawing."""
import pytest

from markush.formulas.designs import comparison
from tests.formulas.test_conserved_rings import rows_for


@pytest.mark.parametrize("case", ["recover", "ambiguous", "timeout", "wrong-id", "worse", "no-proof", "extended"])
def test_partial_resume_cannot_lose_confirmed_rows_or_publish_a_witness_as_assignments(monkeypatch, case):
    rows = rows_for(["NC(C)C#N", "NC(CC)C#N", "NC(F)C#N", "NC(Cl)C#N"])
    narrow = dict(core="NC(C[*:1])C#N", name="series")
    full = dict(core="NC([*:1])C#N")
    witness = dict(core="NC([*:1])[*:2]")
    real = comparison.evaluate
    _, narrow["assignments"], _ = real(narrow, rows)
    _, full["assignments"], _ = real(full, rows)
    assert len(narrow["assignments"]) == 2 and len(full["assignments"]) == 4
    identifiers = list(full["assignments"])
    witness["assignments"] = dict.fromkeys(identifiers, [])
    calls = []

    def propose(*args, **kwargs):
        calls.append(kwargs["previous"])
        if len(calls) == 2 and case == "timeout":
            raise TimeoutError
        group = witness if len(calls) == 1 else full
        return dict(group=group, search=dict(limited=True, deadline=True),
                    check=dict(verified=3 if case == "no-proof" else 4, missing=0, extra=0))

    def evaluate(formula, records):
        if formula["core"] == witness["core"]:
            unresolved = [dict(id=i, code="search_limited", reason="timeout") for i in identifiers]
            return dict(matched=[], verified=[], ambiguous=[], unresolved=unresolved), {}, {}
        summary, terms, pending = real(formula, records)
        if formula["core"] == full["core"]:
            if case == "wrong-id":
                summary["verified"][0] = "other"
            elif case == "ambiguous":
                key = next(k for k in terms if k not in narrow["assignments"])
                summary["matched"].remove(key)
                summary["ambiguous"].append(key)
                terms.pop(key)
            elif case == "worse":
                key = next(iter(narrow["assignments"]))
                summary["matched"].remove(key)
                summary["ambiguous"].append(key)
                terms.pop(key)
        return summary, terms, pending

    monkeypatch.setattr(comparison, "propose_total_formula", propose)
    monkeypatch.setattr(comparison, "evaluate", evaluate)
    monkeypatch.setattr(comparison, "experiment", lambda *a, **kw: dict(limited=True, proposals=[]))
    monkeypatch.setattr(comparison, "challengers", lambda *a, **kw: [])
    prior = dict(goal="balanced", status="partial", _search={"search": {"limited": True}})
    result = comparison.compare_designs(rows, [dict(groups=[narrow])], lambda *a: None,
                                        goal="single", extended=case == "extended", previous=prior)
    assert calls == [prior["_search"]] + ([] if case in ("no-proof", "extended") else [None])
    assert set(result["existing"]["matched"]) == set(narrow["assignments"])
    if case in ("recover", "ambiguous"):
        assert result["status"] == ("found" if case == "recover" else "ambiguous")
        best = result["options"][0]
        assert set(best["matched"]) > set(narrow["assignments"])
        assert len(best["ambiguous"]) == int(case == "ambiguous")
        assert set(best["matched"] + best["ambiguous"]) == set(identifiers)
        assert result["search"]["excluded_ms"] >= result["search"]["single_retry_ms"]
    else:
        assert result["status"] == "partial"
        assert not any(p["matched"] for p in result["options"])
