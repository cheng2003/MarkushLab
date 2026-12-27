"""Agent proposals are checked in memory, independently of a remote model."""
import json
from time import monotonic

import pytest

from markush import workbuddy_sdk as sdk
from markush.chemistry import split_linked_r_values
from markush.drawing_rules import measure_options, teaching_conditions
from tests.support import stage_01
from tests.support.stage1_drawing import setup, start
from tests.support.workflow import good


BASE = "O=C1CCCCN1c1cc({})ccc1Cl"
project_client = stage_01.project_client


def drawing(project, tails=("CCO","CCN","CCF"), sites="[*:7][*:4]"):
    rows = "".join(f"{key},{BASE.format(tail)}\n" for key,tail in zip("ABC",tails))
    client, root, _, path = setup(project, ("id,SMILES\n"+rows).encode())
    body, trial = start(client,root,path,core=BASE.format(sites))
    return client, root, path, body, trial


@pytest.fixture
def model(monkeypatch, tmp_path, project_client):
    (tmp_path/"instance"/"auto-linked-chain-ai").touch()
    prompts, actions = [], []

    def reply(prompt, **kwargs):
        prompts.append(json.loads(prompt.splitlines()[-1]))
        return json.dumps(actions.pop(0)), {}

    monkeypatch.setattr(sdk, "available", lambda:True)
    monkeypatch.setattr(sdk, "api_keys", lambda:[])
    monkeypatch.setattr(sdk, "complete", reply)
    return actions, prompts


def match(**conditions):
    return dict(tool="match", conditions=conditions)


def ask(data, text, **kwargs):
    client, root, path, body, trial = data
    report = good(client.post(path+"/compare",json=dict(body, instruction=text, interpret=True,
                   use_model=True, family=trial["families"][0]["key"], **kwargs)))
    assert good(client.get(root))["project"]["head_id"] is None
    return report


def test_ambiguous_evidence_can_be_refined_without_sending_structures(project_client, model):
    data = drawing(project_client)
    actions, prompts = model
    actions.extend([match(R7=["含碳"]), match(R7=["含碳","仅亚甲基"])])
    report = ask(data,"R7 请只拿靠母核的一个亚甲基")
    assert report["model_status"] == "interpreted"
    assert report["preselected"] is report["selected"] is None
    assert [r["ambiguous"] for r in report["history"]] == [3,0]
    assert len(prompts) == 2 and prompts[1]["results"][-1]["ambiguous"] == 3
    assert set(prompts[0]) == {"preferences","facts","results","remaining_rounds"}
    assert "O=C1" not in str(prompts) and "重原子数" not in str(prompts)
    plan = report["combined"]
    assert plan["ids"] == list("ABC") and plan["after"] == 3
    client, root, path, body, trial = data
    for pick in plan["picks"]:
        family = next(f for f in trial["families"] if f["key"] == pick["family"])
        option = next(o for o in family["options"] if o["key"] == pick["option"])
        assert all(split_linked_r_values(option["assignments"][key])[0]["R7"] == "C([*:1])[*:7]"
                   for key in pick["ids"])
    checked = good(client.post(path+"/preview",json=dict(body,selections=plan["picks"])))["strict"]
    assert checked["extra_count"] == plan["extra_count"] and not checked.get("blocked_reasons")
    assert good(client.get(root))["project"]["head_id"] is None


def test_large_branched_menu_uses_full_sets_before_joint_check(project_client, model, monkeypatch):
    data = drawing(project_client,("N(C)Cc2ccc(Cl)cc2","N(CC)Cc2ccc(F)cc2","N(CCC)Cc2ccccc2"),
                   "[*:7]([*:4])[*:9]")
    client, _, path, body, trial = data
    text = "中间的 R7 仅氮，R4 给饱和碳链，R9 要含苯环"
    assert all(len(f["options"])>5 for f in trial["families"])
    assert good(client.post(path+"/assist", json=dict(body,instruction=text)))["follow_up"]
    model[0].append(match(R7=["仅氮"],R4=["饱和碳链"],R9=["含苯环"]))
    report = ask(data,text)
    assert report["skipped"] and report["combined"]["ids"] == list("ABC")
    assert report["combined"]["after"] == 3
    monkeypatch.setattr("markush.cut_rules.segment_facts", lambda *_: pytest.fail("budget exceeded"))
    assert measure_options(trial,list("ABC"),monotonic()+5,limit=8) == {}
    assert measure_options(trial,list("ABC"),monotonic()-1) == {}


@pytest.mark.parametrize("text,actions", [
    ("R7 含碳", [match(R7=["含碳"]), match(R7=["含碳","仅亚甲基"])]),
    ("R7 含碳", [match(R7=["含碳"]), match(R7=["含碳","重原子数2"])]),
    ("R7 含碳", [match(R7=["含碳"],R4=["从碳起"])]),
    ("R7 含碳", [match(R7=["含碳"]), dict(tool="interpret",conditions={"R7":"亚乙基"})]),
    ("R7 取亚甲基", [match(R7=["仅亚乙基"])]),
    ("R7 为亚甲基，请整组沿用这个约定", [dict(tool="interpret",conditions={"R7":"亚乙基"})]),
    ("R7 只拿一段亚甲基", [match(R7=["含碳"]),match(R7=["仅亚甲基"])]),
    ("R7 只拿一段亚甲基", [dict(match(R7=["仅亚甲基"]), ids=["A"])]),
])
def test_invented_conditions_and_contradictions_do_not_reach_user(project_client, model, text, actions):
    model[0].extend(actions)
    report = ask(drawing(project_client),text)
    assert not report.get("interpretation") and not report.get("combined")
    assert report["model_status"] != "interpreted"


@pytest.mark.parametrize("text", ["R7 待定", "R7 拿 –OCH₂CH₂–", "R7 保留 CH2CH2", "R7 先给氮，除外的另说"])
def test_unverifiable_text_stays_local(project_client, model, text):
    report = ask(drawing(project_client),text)
    assert not model[1] and report["model_status"] == "needs_input"


def test_proposed_subset_never_touches_held_or_excluded(project_client, model):
    model[0].append(match(R7=["仅亚甲基"]))
    report = ask(drawing(project_client),"R7 取紧连环的亚甲基",held_ids=["B"],excluded_ids=["C"])
    assert report["combined"]["ids"] == ["A"]


def test_transfer_of_distinguishing_boundary_is_local_and_requires_confirmation(project_client, model):
    client, root, path, body, trial = drawing(project_client)
    family, = trial["families"]
    option = next(o["key"] for o in family["options"] if "R7=C([*:1])[*:7]" in o["assignments"]["A"])
    example = dict(ids=["A"],option=option,family=family["key"])
    request = dict(body,propagate=True,selections=[example],family=family["key"],held_ids=["A","C"])
    report = good(client.post(path+"/compare",json=request))
    plan = report["transfer"]
    assert plan["ids"] == ["B"] and plan["examples"] == ["A"] and plan["after"] == 2
    current = dict(request, manual_ids=["A"])
    assert client.post(path+"/compare", json=current).status_code == 409
    accepted = good(client.post(path+"/compare", json={**current, "held_ids":["C"]}))
    assert accepted["transfer"]["ids"] == ["B"] and accepted["transfer"]["examples"] == ["A"]
    assert "仅亚甲基" in plan["conditions"]["R7"]
    for extra in [dict(lock=True),dict(instruction="R7 另有安排")]:
        assert not good(client.post(path+"/compare",json=dict(request,**extra)))["transfer"]
    assert client.post(path+"/compare",json=dict(request,use_model=True)).status_code == 400
    assert not model[1] and not good(client.get(root))["project"]["head_id"]
    rows = measure_options(trial,list("ABC"),monotonic()+4)
    other = next(o["key"] for o in family["options"] if o["key"] != option)
    assert not teaching_conditions(rows,dict(A=option,C=other))
    conflict = dict(ids=["C"],option=other,family=family["key"])
    assert not good(client.post(path+"/compare",json=dict(request,selections=[example,conflict])))["transfer"]


def test_boundary_transfer_keeps_the_adjacent_roles():
    # A unique two-carbon linker does not justify moving an oxygen to
    # the terminal ring when the terminal group in the example starts at N.
    original = {"R1": {"仅醚氧"}, "R2": {"仅亚乙基"}, "R3": {"从环氮起"}}
    other = {**original,"R2":{"仅亚甲基"}}
    rows = {"A": ("F1", {"O1":original, "O2":other})}
    assert teaching_conditions(rows, {"A":"O1"}) == original


def test_transfer_does_not_silently_replace_an_older_teaching_choice(project_client, model):
    from tests.support.stage1_drawing import save

    client, root, path, body, trial = drawing(project_client)
    family, = trial["families"]
    old = next(o for o in family["options"] if "R7=C([*:1])[*:7]" not in o["assignments"]["A"])
    selection = dict(ids=["A"], option=old["key"], family=family["key"])
    revision = save(client, path, dict(body, selections=[selection]))
    body, trial = start(client, root, path, revision, core=BASE.format("[*:7][*:4]"))
    affected = next(f for f in trial["families"] if "A" in f["ids"])
    target = next(f for f in trial["families"] if "B" in f["ids"])
    new = next(o for o in affected["options"] if "R7=C([*:1])[*:7]" in o["assignments"]["A"])
    assert "A" not in new["suggested_ids"]
    selection = dict(ids=["A"], option=new["key"], family=affected["key"])
    changed = dict(body, propagate=True, family=target["key"], selections=[selection])
    assert not good(client.post(path + "/compare", json=changed))["transfer"]
    explicit = good(client.post(path + "/compare", json=dict(changed, manual_ids=["A"])))["transfer"]
    assert explicit["examples"] == ["A"] and explicit["ids"] == ["B", "C"]
    assert not model[1] and good(client.get(root))["project"]["head_id"] == revision


def test_position_explanations_must_agree_on_the_target(project_client):
    from markush.contracts import DrawingComparison
    from markush.drawing_advisor import DrawingTools

    _, _, _, body, trial = drawing(project_client)
    family, = trial["families"]
    example = next(o["key"] for o in family["options"] if "R7=C([*:1])[*:7]" in o["assignments"]["A"])
    other = next(o["key"] for o in family["options"] if o["key"]!=example)
    trial["position_choices"] = [
        dict(options_by_id={"A":example, "B":example, "C":other}),
        dict(options_by_id={"A":example, "B":other, "C":example}),
    ]
    request = DrawingComparison(**body, family=family["key"],propagate=True,
                                selections=[dict(ids=["A"], family=family["key"], option=example)])
    tools = DrawingTools("local",None,[],None,{},[],trial,request)
    assert tools.transfer() is None


def test_whole_rule_incompatible_with_one_row_cannot_promote_survivors(project_client, model):
    data = drawing(project_client,("CCO","CCCO","CCCCO"))
    # The two words both occur in each row's vocabulary. Only the shortest
    # chain has a cut that can satisfy the conjunction.
    model[0].append(match(R7=["仅亚乙基"],R4=["从氧起"]))
    report = ask(data,"R7 仅亚乙基，R4 从氧起")
    assert report["history"][0]["unmatched"] == 2
    assert not report.get("combined") and report["model_status"] == "needs_input"


@pytest.mark.parametrize("preference", ["R7 与 R4 分界还没定", "R7 包含氧，R4 也算同一颗氧"])
def test_undecided_and_shared_atoms_require_separate_choices(project_client, model, preference):
    report = ask(drawing(project_client), preference)
    assert not model[1] and report["model_status"]=="needs_input"


def test_repair_one_impossible_site_must_retain_the_other_two(project_client, model):
    data = drawing(project_client,("N(CC)C(=O)C","N(C)C(=O)CC","N(CCC)C(=O)C"),
                   "[*:7]([*:4])[*:9]")
    text = "R7 是酰胺氮，两个分支中烷基归 R4，R9 从羰基碳起"
    model[0].extend([match(R7=["仅酰胺氮"],R4=["从羰基碳起"],R9=["从羰基碳起"]),
                     match(R7=["仅酰胺氮"],R4=["饱和碳链"],R9=["从羰基碳起"])])
    report = ask(data,text)
    failed, repaired = report["history"]
    assert failed["unmatched"]==3 and "饱和碳链" in failed["repairs"]["R4"]
    assert repaired["unique"]==3 and report["combined"]["ids"]==list("ABC")
    assert report["preselected"] is None
    assert "repairs" in model[1][1]["results"][-1]


@pytest.mark.parametrize("replacement", [
    dict(R7=["含氮"],R4=["饱和碳链"],R9=["从羰基碳起"]),
    dict(R7=["仅酰胺氮"],R4=["从氮起"],R9=["从羰基碳起"]),
])
def test_repair_cannot_rewrite_two_sites_or_invent_terms(project_client, model, replacement):
    data = drawing(project_client,("N(CC)C(=O)C","N(C)C(=O)CC","N(CCC)C(=O)C"),
                   "[*:7]([*:4])[*:9]")
    model[0].extend([match(R7=["仅酰胺氮"],R4=["从羰基碳起"],R9=["从羰基碳起"]),match(**replacement)])
    report = ask(data,"R7 是酰胺氮，两个分支中烷基归 R4，R9 从羰基碳起")
    assert not report.get("combined") and report["model_status"]=="invalid"


def test_prompt_recovery_does_not_execute_bare_operator(project_client, model):
    model[0].extend([match(R7=["仅"]),match(R7=["仅亚甲基"])])
    report = ask(drawing(project_client),"R7 只许放一个亚甲基")
    assert report["history"][0]["tool"]=="clarify"
    assert report["combined"]["ids"]==list("ABC") and len(model[1])==2


def test_conventional_choices_also_need_verified_cuts_when_applying_across_groups(project_client, model):
    from tests.support.workflow import wait_job
    data = drawing(project_client,("c2ccc(F)cc2","c2ccc(C#N)cc2","c2ccc(OC)cc2"))
    client,root,path,_,_ = data
    core = BASE.format("[*:7][*:4]")
    job = good(client.post(path,json=dict(core=core,expected_head=None,check_cut_preference=True)))["job_id"]
    trial = wait_job(client,root,job)
    assert trial["reviewed_cut_ids"] == ["A","B"]
    model[0].append(match(R7=["仅对亚苯基"],R4=["其余"]))
    body = dict(job_id=job,expected_head=None)
    report = ask((client,root,path,body,trial),"R7 只取对亚苯基，R4 收其余部分")
    assert report["combined"]["ids"]==list("ABC")


def test_compound_noun_cannot_be_split_or_ignored_by_a_rule(project_client, model):
    data = drawing(project_client,("CC(Cl)Cl","CCC(Cl)Cl","C(C)C(Cl)Cl"))
    text = "侧链末端二氯甲基分一栏，前段碳链另算"
    model[0].extend([match(R4=["仅氯"]),match(R7=["从碳起"]),match(R4=["仅二氯甲基"])])
    for _ in range(2):
        report = ask(data,text)
        assert not report.get("combined") and report["model_status"]=="invalid"
    menu = model[1][0]["facts"]["R4"]
    assert "仅二氯甲基" in menu and not set(menu).intersection({"仅氯","含氯","仅甲基","含氯甲基"})
    report = ask(data,text)
    assert report["combined"]["ids"]==list("ABC")


def test_carbon_boundary_cannot_be_narrowed_to_a_saturated_carbon(project_client, model):
    data = drawing(project_client,("N2CCCCC2C(=O)C","N2CCCCC2CC","N2CCCCC2C(=O)CC"))
    model[0].append(match(R7=["含环"],R4=["从饱和碳起"]))
    report = ask(data,"R7 留整个环，紧邻环的第一个碳开始归 R4")
    assert "从饱和碳起" not in model[1][0]["facts"]["R4"]
    assert "从碳起" in model[1][0]["facts"]["R4"]
    assert report["model_status"]=="invalid" and not report.get("combined")


def test_phenylene_locants_use_the_ring_distance_not_the_first_digit():
    from markush.cut_preferences import site_instruction

    for n, expected in enumerate("邻间对", 2):
        assert site_instruction(f"R1 为 1,{n}-亚苯基",{}) == f"R1 为 {expected}亚苯基"
    assert site_instruction("R1 为 11,2-亚苯基",{})=="R1 为 11,2-亚苯基"


def test_outer_ring_keyword_does_not_move_the_entire_bridge_to_the_tail(project_client,model):
    data = drawing(project_client,("C23CC(N)(C2)C3","C23CC(OC)(C2)C3","C23CC(C(=O)O)(C2)C3"))
    text = "双环[1.1.1]戊烷占连接位置，后面另算"
    model[0].extend([match(R4=["环及全部外侧取代基"]),match(R7=["仅双环[1.1.1]"],R4=["其余"])])
    vetoed = ask(data,text)
    assert not vetoed.get("combined") and vetoed["model_status"]=="invalid"
    report = ask(data,text)
    assert "仅双环[1.1.1]" in model[1][0]["facts"]["R7"]
    assert data[-1]["auto"]["A"][1]=="R4=N[*:1]"
    assert report["combined"]["ids"]==["B","C"] and report["combined"]["after"]==3


def test_link_length_requires_independent_anchors_and_an_unbroken_alkylene(project_client,model):
    client, _, path, body, trial = drawing(project_client,("OCCN2CCCCC2","OCCCN2CCOCC2","OCCOCCN2CCCCC2"),
                                           "[*:7][*:9][*:4]")
    from markush.cut_rules import segment_facts
    f = next(f for f in trial["families"] if "A" in f["ids"])
    def matches(o):
        parts = segment_facts(trial["core"],o["assignments"]["A"])
        return "仅醚氧" in parts["R7"] and "仅亚乙基" in parts["R9"] and "从环氮起" in parts["R4"]
    choice, = [o for o in f["options"] if matches(o)]
    example = dict(ids=["A"],option=choice["key"],family=f["key"])
    focus = next(g["key"] for g in trial["families"] if "B" in g["ids"])
    request = dict(body,propagate=True,selections=[example],family=focus)
    plan = good(client.post(path+"/compare",json=request))["transfer"]
    assert plan["variable_linker"]=="R9" and plan["ids"]==["B"]
    assert "直链亚烷基" in plan["conditions"]["R9"] and "仅亚乙基" not in plan["conditions"]["R9"]
    assert not model[1]


def test_words_are_bound_to_the_named_site_in_both_model_protocols(project_client, model):
    data = drawing(project_client, ("COCC","COCCC","COC(C)C"))
    text = "R7放到氧为止，R4从紧跟着的碳开始。"
    actions, prompts = model
    actions.extend([match(R7=["到碳止"], R4=["从氧起"]),
                    dict(tool="interpret",conditions={"R7":"亚甲基","R4":"其余"}),
                    match(R7=["到氧止"], R4=["从碳起"])])
    for instruction in (text, "R7一直写到氧，R4接后半截。"):
        result = ask(data, instruction)
        assert result["preselected"] is None and not result.get("combined")
        assert not result["interpretation"]
    assert "到碳止" not in prompts[0]["facts"]["R7"]
    assert "从氧起" not in prompts[0]["facts"]["R4"]
    result = ask(data,text)
    assert result["combined"]["ids"] == list("ABC")


@pytest.mark.parametrize("text", [
    "内侧放到氧为止，外侧从紧跟着的碳开始。",
    "R7放到氧为止 R4从紧跟着的碳开始。",
    "R7放到氧为止、R4从紧跟着的碳开始。",
])
def test_boundary_clauses_cannot_exchange_words_without_commas(text):
    from markush.cut_preferences import available_conditions
    vocab = {k:["从氧起","到碳止","到氧止","从碳起"] for k in ("R4","R7")}
    words = available_conditions(vocab,text,["R7","R4"])
    assert "到氧止" in words["R7"] and "从氧起" not in words["R4"]
    assert "从碳起" in words["R4"] and "到碳止" not in words["R7"]


def test_incomplete_group_name_requires_a_full_condition_not_automatic_equality(project_client,model):
    data = drawing(project_client,("OCC","OCN","OCF"))
    model[0].extend([match(R7=["醚氧"],R4=["其余"]),match(R7=["仅醚氧"],R4=["其余"])])
    report = ask(data,"R7只拿醚氧，R4接收剩余部分。")
    assert report["history"][0]["tool"]=="clarify"
    assert report["combined"]["ids"]==list("ABC")


def test_coarse_taught_hit_cannot_preselect_a_repeated_cut(project_client, model):
    from tests.support.stage1_drawing import save
    client,root,path,base,trial = drawing(project_client,("CCCN","CCCC"))
    family, = trial["families"]
    option = next(o for o in family["options"] if "R7=C([*:1])[*:7]" in o["assignments"]["A"])
    original = dict(family=family["key"],option=option["key"],ids=["A"])
    head = save(client,path,dict(base,selections=[original]))
    base,trial = start(client,root,path,head,core=BASE.format("[*:7][*:4]"))
    family, = trial["families"]
    model[0].append(dict(tool="finish",trial=3))
    report = good(client.post(path+"/compare",json=dict(base,family=family["key"],selections=[original],
                                  held_ids=["A"],use_model=True)))
    assert report["model_selected"]==3 and report["preselected"] is None
    assert any(e["matching_taught"] for e in model[1][0]["measured"])


def test_explicit_rule_checks_the_entire_menu_beyond_the_class_budget(project_client,monkeypatch):
    from tests.support.workflow import wait_job
    from markush import drawing_assist

    core = "COc1nc({})cc(F)c1Br"
    tails = ("CC","CCC","CCCl","CCOC","CCCC","CCCOC","CCCN","CCCOCC","CCCF","CCCCO")
    csv = "id,SMILES\n"+"".join(f"T{i},{core.format('N'+t)}\n" for i,t in enumerate(tails))
    client,root,_,path = setup(project_client,csv.encode())
    job = good(client.post(path,json=dict(core=core.format("[*:19][*:2]"),expected_head=None,
                                          check_cut_preference=True)))["job_id"]
    trial = wait_job(client,root,job)
    assert len(trial["families"])==10
    request = dict(job_id=job,expected_head=None,instruction="R19为胺氮，剩下的片段都放入R2")
    result = good(client.post(path+"/assist",json=request))
    assert not result["follow_up"] and not result["questions"] and result["attempts"]==1
    picks = result["selections"]
    assert {k for p in picks for k in p["ids"]}=={f"T{i}" for i in range(len(tails))}
    by_id = {(f["key"],o["key"]):o["assignments"] for f in trial["families"] for o in f["options"]}
    for p in picks:
        for key in p["ids"]:
            links,_ = split_linked_r_values(by_id[p["family"],p["option"]][key])
            assert links["R19"]=="N([*:1])[*:19]"
    verified = good(client.post(path+"/preview",json=dict(request,selections=picks)))["strict"]
    assert verified["after"]==10 and verified["scope_complete"] and not verified["extra_count"]
    # No shortcut on a tie, incomplete scope, or failure to finish all options.
    for patch in ({"check_preference":lambda *a,**kw:(True,"")},
                  {"clean_stage1":lambda *a:False},{"MAX_OPTION_CHECKS":3}):
        with monkeypatch.context() as guarded:
            for attr,value in patch.items():
                guarded.setattr(drawing_assist,attr,value)
            partial = good(client.post(path+"/assist",json=request))
            assert partial["question_count"] and not partial.get("preview_id")
    assert good(client.get(root))["project"]["head_id"] is None
