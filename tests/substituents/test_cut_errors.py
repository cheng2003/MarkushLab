"""Distinguish an invalid cut, an incomplete search and an internal error."""
import pytest

from markush.chemistry import normalize_markush_smiles, rebuild
from markush.errors import InvalidInput
from markush.substituents.review import cut_preview as cuts


def proposal(core, values, **options):
    group = dict(name="test", core=normalize_markush_smiles(core),
                 assignments={key: [v + "[*:1]"] for key, v in values.items()})
    config = cuts._connection(group, "R1")
    fragment, _ = cuts.single_anchor_fragment(group["assignments"]["A"], *config[1:])
    rows = [dict(id=k, key=rebuild(group["core"], parts), problems=[])
            for k, parts in group["assignments"].items()]
    request = cuts.Cut(line=2, group="test", slot="R1", **options)
    return cuts._proposal({"groups": [group], "claims": []}, group, rows,
                          dict(verified_ids=list(values)), "A", request, (set(), {}, []), config, fragment)


def test_chain_range_violation_is_recoverable():
    assert proposal("NC[C2-C3]", {"A": "CCC"}, scope="one", bond=0)[1]
    with pytest.raises(InvalidInput, match="C2-C3"):
        proposal("NC[C2-C3]", {"A": "CCC"}, scope="one", bond=1)


def test_limited_search_defers_only_the_unverified_row():
    args = dict(scope="group", bond=0, additional=[2])
    _, normal, ok, *_ = proposal("NC[*:1]", {"A": "CCCC", "B": "C"*5}, **args)
    assert len(normal) == 2 and not ok
    draft, changes, skipped, *_ = proposal("NC[*:1]", {"A": "CCCC", "B": "C"*32}, **args)
    assert [r["id"] for r in changes] == ["A"]
    assert len(skipped) == 1 and skipped[0]["id"] == "B" and "上限" in skipped[0]["reason"]
    assert draft["groups"][0]["assignments"]["B"] == ["C"*32 + "[*:1]"]


def test_unexpected_failure_does_not_enter_skip_messages(monkeypatch):
    def broken(*args, **kwargs):
        raise ValueError("private details")
    monkeypatch.setattr(cuts, "rebuild", broken)
    with pytest.raises(ValueError) as e:
        proposal("NC[C2-C3]", {"A": "CCC"}, scope="one", bond=0)
    assert type(e.value) is ValueError
