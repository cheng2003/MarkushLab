"""Verify the structural boundary using the real adapter and a local response."""

from markush.agents.representative_advice import rank_proposals
from markush.formulas.designs.advice_types import RankingCandidate, Recommendation, Unavailable


def test_validated_advice_contains_a_local_id_but_prompt_does_not():
    option: RankingCandidate = dict(
        id="local-action-identifier",
        operation="R",
        atoms=[1],
        matched=["private-molecule-id"],
        ambiguous=[],
        gained=[],
        lost=[],
        fixed=3,
        labels=["R1"],
        next_moves=[dict(id="X1", operation="X", atom=1)],
    )

    def send(prompt, before_send, validate, **kwargs):
        assert before_send()
        assert "private-molecule-id" not in prompt and option["id"] not in prompt
        assert validate(dict(action="A1", reason="x", next="X2")) is None
        return validate(dict(action="A1", reason=" 本地候选 ", next="X1"))

    result = rank_proposals([option], lambda: True, available=lambda _: True, send=send)
    assert result.keys() == Recommendation.__required_keys__
    assert result["action"] == option["id"] and result["next"] == "X1"
    assert result["reason"] == "本地候选"
    skipped = rank_proposals([option], lambda: False, available=lambda _: False, send=send)
    assert skipped.keys() == Unavailable.__required_keys__
    assert skipped["warning"]
