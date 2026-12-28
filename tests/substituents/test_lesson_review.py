import json

from markush.agents import lesson_advisor as advisor


def test_incomplete_trial_is_evidence_only(monkeypatch):
    def complete(*args, **kwargs):
        return json.dumps({"tool": "trial", "conditions": {"R1": ["仅醚氧"]}}), {}

    monkeypatch.setattr(advisor.workbuddy_sdk, "complete", complete)
    plan = dict(
        ids=["a"],
        picks=[dict(family="F1", option="O2", ids=["a"])],
        remaining=1,
        scope_complete=False,
        extra_count=4,
        after=1,
        conditions={"R1": ["仅醚氧"]},
    )

    def run(**updates):
        return advisor.refine(
            "R1取醚氧",
            "",
            ["R1"],
            {"R1": {"仅醚氧"}},
            0,
            2,
            {"warning": "unparsed"},
            lambda *args: {**plan, **updates},
            lambda: True,
        )

    result = run()
    assert not result.get("picks") and not result.get("ids") and not result["used_model"]
    evidence = result["analysis"]["review"]
    assert evidence["rows"] == [{"id": "a", "family": "F1", "option": "O2"}]
    assert not {"picks", "ids"} & evidence.keys()
    assert evidence["extra_count"] == 4 and result["analysis"]["replies"] == 1
    assert "review" not in run(ownership_changes=["a"])["analysis"]
    assert "review" not in run(picks=[])["analysis"]
