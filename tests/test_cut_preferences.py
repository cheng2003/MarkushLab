"""Synthetic chains and a stubbed model. No SDK process, key or network."""
import json

import pytest
from rdkit import rdBase

from markush import workbuddy_sdk
from markush.chain_advisor import compare_chain_plans
from markush.chain_tools import CutTools
from markush.contracts import ChainComparison
from markush.cut_preferences import check_preference
from markush.stage1_mutations import combo_key
from scripts.stage1_agent_comparison import THREE, prepare


ESTER = "靠母核留亚甲基，酯基中的羰基单列，外侧为甲氧基。"
# Numbering and assignment order intentionally differ from distance to the core.
CORE = "Nc1ccc([*:9][*:4][*:7])cc1"
RIGHT = ["R4=O=C([*:1])[*:2]", "R7=CO[*:2]", "R9=C([*:1])[*:9]"]
WRONG = ["R4=O=C(O[*:2])[*:1]", "R7=C[*:2]", "R9=C([*:1])[*:9]"]


def check(text, *rows, core=CORE, classes=1):
    return check_preference(text, core, dict(classes=[{}] * classes, assignments=dict(enumerate(rows))))[1]


@pytest.mark.parametrize("instruction", [
    ESTER, "近端留亚甲基，羰基单列，末端只放甲氧基", "第二段仅留羰基", "R4 为羰基",
    "甲氧基放在R7", "最外侧是甲氧基", "中间段只放羰基", "酯基中的羰基单独成一段",
])
def test_every_actual_assignment_is_checked_with_real_atom_ownership(instruction):
    assert check(instruction, RIGHT) == ""
    assert "1 条" in check(instruction, RIGHT, WRONG)
    assert "2 条" in check(instruction, WRONG, RIGHT, WRONG)


@pytest.mark.parametrize("text", [
    "最好把羰基单列", "不要把羰基单列", "羰基单列或外侧为甲氧基", "羰基单列，可以吗？",
    "如果可行，外侧为甲氧基", "不要求羰基单列，外侧为甲氧基", "例如，外侧为甲氧基",
    "只考虑第一类，外侧为甲氧基", "保留甲氧基", "R70为甲氧基", "R7a是甲氧基",
])
def test_ambiguous_or_qualified_language_never_vetoes(text):
    assert not check(text, WRONG)


def test_scope_and_position_must_be_unambiguous():
    assert not check(ESTER, WRONG, RIGHT, classes=2)
    assert "1 条" in check("全部编号均" + ESTER, WRONG, RIGHT, classes=2)
    fork = ["R4=[*:4]C([*:1])[*:2]", "R7=[*:1]F", "R9=[*:2]N"]
    assert not check("外侧只放氯", fork, core="Cc1ccc([*:4]([*:7])[*:9])cc1")
    assert not check("中间为羰基", ["R9=[*:9]O[*:1]", "R4=[*:1]C"], core="C[*:9][*:4]")


def test_presence_is_weaker_than_exclusive_ownership_and_context_matters():
    assert not check("R4保留羰基", WRONG)
    assert check("R4只留羰基", WRONG)
    assert not check("酰胺中的羰基单列", WRONG)
    amide = [WRONG[0].replace("(O[", "(N["), *WRONG[1:]]
    assert check("酰胺中的羰基单列", amide)
    assert not check("酯基中的羰基单列", amide)
    # Same C/O counts as methoxy, attached through carbon instead of oxygen.
    alcohol = [RIGHT[0], "R7=OC[*:2]", RIGHT[2]]
    assert check("末端为甲氧基", alcohol)


def test_single_bond_and_explicit_hydrogen_are_distinct():
    direct = [RIGHT[2], "R4=[*:1][*:2]", "R7=O[*:2]"]
    split_h = [RIGHT[2], "R4=[*:1]O[*:2]", "R7=[H][*:2]"]
    assert not check("中间为单键直连，末位为羟基", direct)
    assert not check("中间为氧，末位为氢", split_h)
    assert check("中间为单键直连，末位为羟基", split_h)
    assert check("中间为氧，末位为氢", direct)


def test_halogen_family_and_ether_are_verified_by_structure():
    chlorine = [RIGHT[2], "R4=[*:1]CC[*:2]", "R7=Cl[*:2]"]
    assert not check("末端只放卤素", chlorine)
    assert check("末端只放卤素", RIGHT)
    ether = ["R9=O([*:1])[*:9]", "R4=[*:1]CC[*:2]", "R7=[*:2]c1ccccc1"]
    rule = "只把醚氧给R9，亚乙基给R4，苯基留给R7。"
    assert not check(rule, ether)
    assert check(rule, RIGHT)
    assert check("末端留醚氧", RIGHT)  # ester oxygen is not ether oxygen


@pytest.fixture
def ester_case(monkeypatch):
    with rdBase.BlockLogs():
        rows, edit, answer = prepare(("synthetic", "Nc1ccc({})cc1", THREE, "CC(=O)OC",
                                      ESTER, ("C", "C(=O)", "OC")))
    monkeypatch.setattr(workbuddy_sdk, "available", lambda: True)
    monkeypatch.setattr(workbuddy_sdk, "api_keys", lambda: [])
    monkeypatch.setattr(workbuddy_sdk, "complete", lambda *a, **kw: pytest.fail("unexpected model call"))
    return rows, edit, answer


@pytest.mark.parametrize("mode", ["single", "multi"])
def test_conflict_only_cancels_the_highlight_after_finish(monkeypatch, mode, ester_case):
    rows, edit, answer = ester_case
    calls = []

    def compare(use_model):
        req = ChainComparison(group="G", use_model=use_model, instruction=ESTER, model_mode=mode)
        return compare_chain_plans(edit["rules"], rows, edit["outcome"], req)

    def fake(prompt, **kwargs):
        calls.append(prompt)
        return json.dumps({"tool": "finish", "trial": number}), {}

    monkeypatch.setattr(workbuddy_sdk, "complete", fake)
    local = compare(False)
    assert local["selected"] and not calls
    assert len(local["trials"]) == 3
    for trial in local["trials"]:
        number = trial["trial"]
        result = compare(True)
        assert result["rounds"] == 1 and result["history"][-1]["trial"] == number
        assert result["model_selected"] == number and result["trials"] == local["trials"]
        assert result["local_selected"] == local["local_selected"]
        assert result["local_preview"] == local["selected"]
        if combo_key(trial["proposal"]["assignments"]["private-row"]) == answer:
            assert result["selected"] == number and result["model_status"] == "recommended"
        else:
            assert result["selected"] is None and result["model_status"] == "needs_input"
            assert result["requires_review"] and "羰基单列" in result["note"] and "甲氧基" in result["note"]
            assert "private-row" not in result["note"] and "[*:" not in result["note"]
    assert len(calls) == 3


def test_lower_ranking_cannot_replace_a_correct_choice_with_a_conflicting_one(monkeypatch, ester_case):
    rows, edit, answer = ester_case
    original = CutTools.trial

    def changed_rank(self, order, source):
        checked = original(self, order, source)
        if combo_key(checked["assignments"]["private-row"]) == answer:
            checked["repair_preview"]["withheld_ids"] = ["synthetic"]
        return checked

    monkeypatch.setattr(CutTools, "trial", changed_rank)
    local = compare_chain_plans(edit["rules"], rows, edit["outcome"], ChainComparison(group="G"))
    number, = [t["trial"] for t in local["trials"] if t["rejected"]]
    assert number != local["local_selected"] and local["selected"] is None
    reply = json.dumps({"tool": "finish", "trial": number})
    monkeypatch.setattr(workbuddy_sdk, "complete", lambda *args, **kwargs: (reply, {}))
    req = ChainComparison(group="G", use_model=True, instruction=ESTER)
    result = compare_chain_plans(edit["rules"], rows, edit["outcome"], req)
    assert result["model_selected"] == number and result["local_selected"] == local["local_selected"]
    assert result["local_preview"] is None
    assert result["selected"] is None and result["model_status"] == "needs_input"
    assert "保留原值" in result["note"] and "羰基单列" in result["note"]


def test_positive_evidence_uses_the_actual_assignment_without_transmitting_it(ester_case, monkeypatch):
    rows, edit, answer = ester_case
    req = ChainComparison(group="G", instruction=ESTER)
    local = compare_chain_plans(edit["rules"], rows, edit["outcome"], req)
    match, = [t for t in local["trials"] if t.get("preference_match")]
    assert combo_key(match["proposal"]["assignments"]["private-row"]) == answer
    assert local["selected"] == local["local_preview"] == match["trial"]
    assert local["requires_review"] and local["rounds"] == 0

    def fake(prompt, **kwargs):
        assert "private-row" not in prompt and "[*:" not in prompt and "preference_conflict" not in prompt
        data = json.loads(prompt.splitlines()[-1])
        assert [obs["preference_match"] for obs in data["observations"]] == [
            t["trial"] == match["trial"] for t in local["trials"]]
        return '{"tool":"abstain"}', {}

    monkeypatch.setattr(workbuddy_sdk, "complete", fake)
    compared = compare_chain_plans(edit["rules"], rows, edit["outcome"], req.model_copy(update={"use_model":True}))
    assert compared["selected"] is None and compared["model_status"] == "abstained"
    assert compared["local_preview"] == match["trial"]


@pytest.mark.parametrize("text", ["不要把羰基单列", "酰胺中的羰基单列", "第一段为亚甲基", "外侧为氯"])
def test_unknown_tied_or_unsatisfied_preference_keeps_every_trial_unselected(ester_case, text):
    rows, edit, _ = ester_case
    result = compare_chain_plans(edit["rules"], rows, edit["outcome"], ChainComparison(group="G", instruction=text))
    assert result["local_selected"] and result["selected"] is None and result["requires_review"]
    assert len(result["trials"]) == 3 and not result["rounds"] and result["note"]


def test_one_unseen_matching_cut_must_pass_a_real_batch_trial_before_use(monkeypatch):
    from markush.chain_advisor import LocalTrialCache
    text = "R4为醚氧，R7为亚乙基，外侧为甲氧基。"
    with rdBase.BlockLogs():
        rows, edit, answer = prepare(("extra", "N#Cc1ccc({})cc1F", THREE, "OCCOC",
                                      text, ("O", "CC", "OC")))
    cache = LocalTrialCache()
    def run(instruction, fixed=False):
        req = ChainComparison(group="G", instruction=instruction)
        return compare_chain_plans(edit["rules"], rows, edit["outcome"], req, fixed=fixed,
                                   cache=cache, snapshot="current")
    baseline = run(text, fixed=True)
    assert baseline["attempts"] == 4 and baseline["selected"] is None
    assert all(t["preference_match"] is False for t in baseline["trials"])
    result = run(text)
    assert result["attempts"] == 5 and result["rounds"] == 0 and result["selected"] == 5
    assert result["timing"]["cache_hits"] == 4 and result["requires_review"]
    last = result["trials"][-1]
    assert last["passed"] and last["preference_match"] and last["source"]=="local"
    assert combo_key(last["proposal"]["assignments"]["private-row"]) == answer
    assert run("外侧必须是氟")["selected"] is None
    assert run("")["attempts"] == 4

    # Rejection by the real batch validator must override a positive atom screen.
    trial = CutTools.trial
    def reject(self, order, source):
        checked = trial(self, order, source)
        if len(order)==1:
            checked["repair_preview"]["can_apply"] = False
        return checked
    monkeypatch.setattr(CutTools, "trial", reject)
    cache = LocalTrialCache()
    blocked = run(text)
    assert blocked["attempts"] == 5 and not blocked["trials"][-1]["passed"]
    assert blocked["selected"] is None and blocked["trials"][-1]["proposal"] is None
