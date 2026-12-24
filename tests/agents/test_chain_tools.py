"""All cases are synthetic. No network credentials or real project files are used."""
import json
from time import monotonic

import pytest
from rdkit import rdBase

from markush import workbuddy_process
from markush import chain_advisor as advisor, chain_session, workbuddy_sdk as sdk
from markush.chain_tools import CutTools, _composition, describe_cut, cut_signature
from markush.chemistry import rebuild
from markush.contracts import ChainComparison
from markush.stage1_mutations import combo_key
from scripts.stage1_agent_comparison import CASES, prepare


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(sdk, "available", lambda:True)
    monkeypatch.setattr(sdk, "api_keys", lambda:[])
    monkeypatch.setattr(sdk, "complete", lambda *a,**kw:pytest.fail("unexpected model call"))


def sample(name):
    with rdBase.BlockLogs():
        case, = [q for q in CASES if q[0]==name]
        rows, edit, answer = prepare(case)
    return case, rows, edit, answer


def compare(monkeypatch, name, answers, *, mode="multi", share=False, preference=None):
    prompts = []
    case, rows, edit, _ = sample(name)
    def complete(prompt, **options):
        assert "private-row" not in prompt and "synthetic" not in prompt
        request = json.loads(prompt.splitlines()[-1])
        prompts.append(request)
        assert options["retries"]==0
        response = answers[len(prompts)-1]
        return response if isinstance(response,tuple) else (json.dumps(response),{})
    monkeypatch.setattr(sdk,"complete",complete)
    req = ChainComparison(group="G",use_model=True,instruction=case[4] if preference is None else preference,
                          model_mode=mode,include_structures=share)
    report = advisor.compare_chain_plans(edit["rules"], rows, edit["outcome"], req)
    return report, prompts


def test_agent_can_request_a_new_chemistry_trial_not_in_local_comparison(monkeypatch):
    result, prompts = compare(monkeypatch, "unclear-chain",
        [dict(tool="trial",order=["P4"]),dict(tool="finish",trial=5)],preference="中间段留三个碳")
    assert len(prompts)==2 and len(prompts[0]["observations"])==4
    assert prompts[1]["observations"][-1]["applied"][0]["code"]=="P4"
    assert prompts[1]["results"]==[dict(round=1,tool="trial",status="ok",trial=5,passed=True)]
    assert result["selected"]==result["model_selected"]==5 and result["attempts"]==5
    assert result["trials"][-1]["source"]=="agent"
    parts = result["trials"][-1]["proposal"]["assignments"]["private-row"]
    assert combo_key(parts)==combo_key(["R4=[*:4]C[*:1]", "R7=[*:1]CCC[*:2]", "R9=[*:2]C"])
    _,rows,edited,_ = sample("unclear-chain")
    assert rebuild(edited["rules"]["groups"][0]["core"],parts)==rows[0]["key"]


@pytest.mark.parametrize("case",["ether","amide","fork","hydrogen","direct","ring-before","four"])
def test_every_exposed_candidate_is_verified_including_fork_and_direct_bonds(case):
    _, rows, edit, expected = sample(case)
    result = advisor.compare_chain_plans(edit["rules"],rows,edit["outcome"],ChainComparison(group="G"))
    assert result["rounds"]==0 and result["requires_review"]
    seen = []
    for t in result["trials"]:
        assert t["passed"] and t["source"]=="local"
        parts = t["proposal"]["assignments"]["private-row"]
        assert rebuild(edit["rules"]["groups"][0]["core"],parts)==rows[0]["key"]
        seen.append(combo_key(parts))
    assert len(seen)==len(set(seen)) and expected in seen


def test_single_opt_in_sends_examples_but_only_explicitly_and_only_when_requested(monkeypatch):
    for share in (False,True):
        result,prompts = compare(monkeypatch, "ether", [dict(tool="finish", trial=2)],share=share,mode="single")
        assert len(prompts)==result["rounds"]==1 and not prompts[0]["allow_trial"]
        assert ("examples" in prompts[0])==share
        if share:
            sample_row, = prompts[0]["examples"]
            assert set(sample_row)=={"molecule","by_trial"} and set(sample_row["by_trial"])=={"1","2","3"}
        else:
            assert "[*:" not in json.dumps(prompts) and "molecule" not in json.dumps(prompts)
    refused,_ = compare(monkeypatch, "ether",[dict(tool="inspect",codes=["P1"])],mode="single")
    assert refused["model_status"]=="invalid" and refused["rounds"]==1


@pytest.mark.parametrize("action", [dict(tool="finish",trial=True),dict(tool="inspect",codes=["P9"]),
                                    dict(tool="compare",trials=[1,1]),dict(tool="finish",trial=2,save=True),
                                    dict(tool="trial",order=[["P2"]]),dict(tool="compare",trials=[1,True]),
                                    ('{"tool":"finish","trial":2,"trial":1}',{})])
def test_invalid_calls_cannot_reduce_the_local_choices(monkeypatch,action):
    result,_ = compare(monkeypatch,"fork",[action])
    assert result["model_status"]=="invalid" and result["rounds"]==1
    assert result["selected"] is None and result["local_selected"] and result["model_selected"] is None
    assert len(result["trials"])==2


def test_neutral_question_or_model_abstention_does_not_pick_an_ambiguous_cut(monkeypatch):
    result,_ = compare(monkeypatch,"unclear-chain",[dict(tool="finish",trial=2)])
    assert result["selected"] is None and result["model_selected"]==2 and result["model_status"]=="needs_input"
    result,_ = compare(monkeypatch,"fork",[dict(tool="abstain")])
    assert result["selected"] is None and result["model_status"]=="abstained" and len(result["trials"])==2


@pytest.mark.parametrize("instruction",["连接氧只能留在 R7 并且只能留在 R4","整个环只归近端和只归外侧",
                                         "这一段仅分给R4又仅分给R9"])
def test_incompatible_exclusive_destinations_never_highlight_a_plan(monkeypatch,instruction):
    result,_=compare(monkeypatch,"ether",[dict(tool="finish",trial=2)],preference=instruction)
    assert result["model_selected"]==2 and result["model_status"]=="needs_input"
    assert result["selected"] is None and result["requires_review"]


@pytest.mark.parametrize("text",["苯环只归内侧，溴只归外侧","氮只归内侧并只归近端",
                                 "碳链只留给 R4 而氧只留给 R7","苯环只归R4且只归内侧"])
def test_separate_subjects_and_aliases_do_not_trigger_conflict(text):
    assert not advisor._conflicting_destinations(text)


def test_model_selection_blocked_by_scope_has_explicit_reason(monkeypatch):
    trial = CutTools.trial
    def different_scope(self,order,source):
        checked = trial(self,order,source)
        if order[0]=="P2":
            checked["repair_preview"]["extra_count"]+=1
        return checked
    monkeypatch.setattr(CutTools,"trial",different_scope)
    report,_=compare(monkeypatch,"fork",[dict(tool="finish",trial=2)])
    assert report["model_status"]=="overridden" and report["model_selected"]==2
    assert report["selected"]==report["local_selected"]==1 and "额外" in report["note"]


def test_cache_ttl_size_isolation_and_new_model_action(monkeypatch):
    cache = advisor.LocalTrialCache(ttl=2)
    clock = [4.0]
    monkeypatch.setattr(advisor,"monotonic",lambda:clock[0])
    cache.put("a",{"items":[1,2]})
    cache.get("a")["items"].append(3)
    assert cache.get("a")=={"items":[1,2]} and cache.get("b") is None
    clock[0]+=2
    assert cache.get("a") is None
    cache.put("big",{"data":"a"*(3*1024*1024)})
    assert cache.get("big") is None


def test_waiter_cannot_exceed_comparison_deadline(monkeypatch):
    gate = sdk.PriorityGate()
    monkeypatch.setattr(sdk,"max_concurrency",lambda:1)
    with gate.slot():
        with pytest.raises(sdk.WorkBuddySDKError),gate.slot(deadline=monotonic()+0.01):
            pytest.fail("no slot available")
    assert gate.status()["waiting"]==gate.status()["active"]==0


def test_no_candidate_or_protected_row_cannot_launch_workbuddy():
    _,rows,edit,_ = sample("fork")
    req=ChainComparison(group="G",use_model=True,include_structures=True)
    result=advisor.compare_chain_plans(edit["rules"],rows,edit["outcome"],req,protected_ids={"private-row"})
    assert not result["trials"] and result["rounds"]==0


def test_sdk_channel_is_scoped_and_checks_turn_and_model(monkeypatch):
    import io
    class Stream:
        def __init__(self, *args, **kwargs):
            assert "fake" not in str(args)
            assert kwargs["env"]["MARKUSH_STAGE1_SDK_KEY"]=="fake"
            assert "MARKUSH_SECRET" not in kwargs["env"] and "DEEPSEEK_API_KEY" not in kwargs["env"]
            self.stdin=io.BytesIO()
            row = json.dumps(dict(model=sdk.MODEL,turn=1,output='{"tool":"abstain"}')).encode()+b"\n"
            self.stdout=io.BytesIO(b'{"stage":"ready"}\n'+row*2)
        def wait(self,timeout):
            return 0
    monkeypatch.setenv("MARKUSH_SECRET","no")
    monkeypatch.setenv("DEEPSEEK_API_KEY","no")
    monkeypatch.setattr(workbuddy_process.subprocess,"Popen",Stream)
    monkeypatch.setattr(sdk,"api_keys",lambda:["fake"])
    monkeypatch.setattr(sdk, "local_only", lambda: False)
    deadline=monotonic()+5
    with chain_session.comparison_channel(True,deadline) as client:
        assert client.complete("test",deadline=deadline,timeout=3)[0]=='{"tool":"abstain"}'
        with pytest.raises(sdk.WorkBuddySDKError):
            client.complete("test",deadline=deadline,timeout=3)
    assert client.task.runner.process.stdin.closed and client.task.runner.process.stdout.closed
    assert sdk.GATE.status()["active"]==0


def test_measured_evidence_is_available_before_any_tool_request(monkeypatch):
    result, prompts=compare(monkeypatch,"ring-after",[dict(tool="finish",trial=1)])
    assert result["prechecked"]==2
    by_code={row["code"]:row for row in prompts[0]["measured"]}
    amounts=[]
    for obs in prompts[0]["observations"]:
        evidence=by_code[obs["applied"][0]["code"]]
        assert evidence["sites"]==["R4","R7"]
        amounts.append([a["aromatic_atoms"] for a in evidence["ranges"]])
    assert amounts==[[[0,0],[6,6]],[[6,6],[0,0]]]
    result,prompts=compare(monkeypatch,"ring-after",[dict(tool="abstain")],mode="single")
    assert not result["prechecked"] and "measured" not in prompts[0]


def test_tied_or_unrelated_teaching_is_not_a_justification(monkeypatch):
    original=CutTools.inspect
    def inspect(self,codes):
        evidence=original(self,codes)
        for e in evidence:
            e.update(taught_checked=1,matching_taught=int(e["code"] in positive))
        return evidence
    monkeypatch.setattr(CutTools,"inspect",inspect)
    for positive,expected in [({"P1"},None),({"P1","P2"},None),({"P2"},2)]:
        result,_=compare(monkeypatch,"fork",[dict(tool="finish",trial=2)],preference="")
        assert result["selected"]==expected


def test_past_deadline_fails_on_an_idle_gate():
    gate=sdk.PriorityGate()
    with pytest.raises(sdk.WorkBuddySDKError),gate.slot(deadline=monotonic()-0.01):
        pytest.fail("a new session cannot start after timeout")
    assert not gate.status()["active"]


def test_cut_evidence_preserves_vacancy_isotopes_charge_and_multiple_bonds():
    for fragment,label in [("[*:4]","不存在"),("[H][*:4]","氢"),("[2H][*:4]","氘"),
                           ("[3H][*:4]","氚"),("[*:4]=[*:1]","双键直连")]:
        assert _composition(fragment)==label
        assert label in describe_cut(["R4"],[cut_signature(fragment)])[0]
    assert "C≡N" in _composition("N#C[*:4]")
    assert "C=O" in _composition("O=C([*:4])[*:1]")
    assert "13C" in _composition("[13CH3][*:4]")
    assert cut_signature("[NH3+][*:4]")!=cut_signature("N[*:4]")
    assert "N+1" in _composition("[NH3+][*:4]")
    with pytest.raises(ValueError):
        cut_signature("CN")


def test_busy_prewarm_still_gets_one_isolated_channel(monkeypatch):
    from pathlib import Path
    import io
    roots=[]
    class FakeProcess:
        def __init__(self,*args,**kwargs):
            root=Path(kwargs["env"]["TEMP"])
            assert root.is_dir()
            roots.append(root)
            self.stdin=io.BytesIO()
            self.stdout=io.BytesIO(b'{"stage":"ready"}\n'+b"".join(
                json.dumps(dict(model=sdk.MODEL,turn=i,output="ok")).encode()+b"\n" for i in (1,2)))
        def wait(self,timeout):
            return 0
    monkeypatch.setattr(workbuddy_process.subprocess,"Popen",FakeProcess)
    monkeypatch.setattr(sdk,"api_keys",lambda:["fake"])
    monkeypatch.setattr(sdk, "local_only", lambda: False)
    monkeypatch.setattr(sdk,"max_concurrency",lambda:1)
    deadline=monotonic()+3
    from contextlib import ExitStack
    with ExitStack() as stack:
        with sdk.GATE.slot():
            client=stack.enter_context(chain_session.comparison_channel(True,deadline))
            assert client.task is None and not roots
        for i in (1,2):
            assert client.complete("test",deadline=deadline,timeout=1)[1]["turn"]==i
        assert len(roots)==1 and sdk.GATE.status()["active"]==1
    assert not roots[0].exists() and sdk.GATE.status()["active"]==0

def test_trial_reuses_only_identical_successful_cuts_within_one_comparison(monkeypatch):
    from markush import chain_tools, linked_r_batch
    _, rows, edit, _ = sample("ether")
    request = ChainComparison(group="G")
    checks, drafts = [], []
    verify = linked_r_batch.chain_split_plan
    preview = chain_tools.preview_repair

    def count_cuts(*args, **kw):
        checks.append(kw["review_cut"])
        return verify(*args, **kw)

    def count_drafts(*args):
        drafts.append(1)
        return preview(*args)

    monkeypatch.setattr(linked_r_batch, "chain_split_plan", count_cuts)
    monkeypatch.setattr(chain_tools, "preview_repair", count_drafts)
    for index in (1, 2):
        tools = CutTools(edit["rules"], rows, edit["outcome"], request, (), ())
        first = tools.trial(["P1"], "local")
        assert first["repair_preview"]["can_apply"]
        first["assignments"]["private-row"].clear()
        again = tools.trial(["P1"], "agent")
        assert rebuild(tools.group["core"], again["assignments"]["private-row"]) == rows[0]["key"]
        assert len(checks) == 2*index-1
        tools.trial(["P2"], "local")
        assert len(checks) == 2*index and len(drafts) == 3*index
