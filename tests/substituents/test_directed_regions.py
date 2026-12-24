"""Synthetic direction and assignment controls. No database outside the test fixture."""
import pytest

from markush.chemistry import import_csv, normalize_markush_smiles, rebuild
from markush.cut_preferences import check_preference
from markush.stage1_drawing import catalog
from tests.support.stage_01 import project_client
from tests.support.stage1_drawing import save, setup, start
from tests.support.workflow import good, wait_job


BASE = "N#Cc1nc({})c(F)cc1Cl"
PAIR = "[*:17][*:6]"
TRIPLE = PAIR + "[*:9]"
ALKYL = "靠近母核的氧和后面的碳链全部归R17，碳支链一并保留。R6以胺氮开始，含氮环保持完整。"
BRANCH = "从靠近母核的胺氮起到醚氧前的碳归R17，包含氮上的甲基。醚氧和末端苯环整体归R6。"
ARYL = "末端苯环连同环上取代基整体归R6，R17只表示两个芳香环间的连接基。两环直接相连时R17为单键。"
THREE = "由内向外，R17仅取胺氮和氮上甲基，R6为碳链及其支链，末端芳氧基整体归R9。"
PARTIAL = "R17只取两个亚甲基，R6包含胺氮，R9包含远端苯环。"


def data(tails):
    return ("id,SMILES\n" + "".join(f"M{i},{BASE.format(t)}\n" for i,t in enumerate(tails))).encode()


def screen(pattern, tail, text):
    core = normalize_markush_smiles(BASE.format(pattern))
    rows = import_csv(data([tail]), retain_unspecified=True)
    trial = catalog(dict(formula=dict(core=core), records=rows, protected=[], history={}, check_cut_preference=True))
    assert not trial["auto"] and trial["families"]
    for family in trial["families"]:
        for option in family["options"]:
            terms = option["assignments"]["M0"]
            assert rebuild(core, terms) == rows[0]["key"]
            match, reason = check_preference(text, core, dict(classes=[1], assignments={"M0":terms}))
            yield match, terms


@pytest.mark.parametrize("tail,pattern,rule,expected", [
    ("OC[C@H](C)N2CCSCC2", PAIR, ALKYL, 1),
    ("OCC(C)(C)CN(C)CC", PAIR, ALKYL, 1),
    ("OCCN(C)C(=O)C", PAIR, ALKYL, 0),
    ("OCCOCN2CCOCC2", PAIR, ALKYL, 0),
    ("OC2CCC2N(C)C", PAIR, ALKYL, 0),
    ("N(C)CCOc2ccc(F)cc2", PAIR, BRANCH, 1),
    ("NCCC(C)Oc2ccc(Br)cc2", PAIR, BRANCH, 1),
    ("N(CC)CCOc2ccc(Br)cc2", PAIR, BRANCH, 0),
    ("N(C)CCOCc2ccc(F)cc2", PAIR, BRANCH, 0),
    ("N(C)CCOc2ncccc2", PAIR, BRANCH, 0),
    ("-c2cnccc2Cl", PAIR, ARYL, 0),
    ("-c2cc(Br)cc(C#N)c2", PAIR, ARYL, 1),
    ("CCOc2cc(C#N)cc(Cl)c2", PAIR, ARYL, 1),
    ("CCc2ccc3ccccc3c2", PAIR, ARYL, 0),
    ("N(C)C[C@H](C)Oc2ccc(C#N)cc2", TRIPLE, THREE, 1),
    ("NCCCOc2ccccc2", TRIPLE, THREE, 1),
    ("N(CC)CCOc2ccccc2", TRIPLE, THREE, 0),
    ("N(C)CCOCc2ccccc2", TRIPLE, THREE, 0),
    ("N(C)CCOC(=O)c2ccccc2", TRIPLE, THREE, 0),
])
def test_directed_region_agreement_requires_the_whole_assignment(tail, pattern, rule, expected):
    results = list(screen(pattern, tail, rule))
    assert sum(ok is True for ok, _ in results) == expected
    if expected:
        assert not any(ok is None for ok, _ in results)


@pytest.mark.parametrize("instruction", [
    THREE + "但有例外", "不要" + THREE, THREE + "仅第一类适用", THREE + "，其余按原稿",
    "R17为两个亚甲基，R6含胺氮，R9可只留苯环或也含氧",
    "R17为两个亚甲基，R6含胺氮，R9只留苯环吗？",
])
def test_qualifiers_are_not_discarded(instruction):
    assert all(ok is None for ok, _ in screen(TRIPLE, "NCCCOc2ccccc2", instruction))


@pytest.mark.parametrize("instruction", ["R6只取末端苯环", "R6仅留末端芳氧基", "R6为碳链"])
def test_an_unsupported_exclusive_or_terminal_instruction_is_not_a_positive_or_a_veto(instruction):
    assert all(ok is None for ok, _ in screen(PAIR, "CCOc2cc(Br)cc(F)c2", instruction))


def test_underspecified_outer_cut_can_be_one_shared_question_but_cannot_be_prefilled(project_client):
    tails = ["CCN(C)CCOc2ccc(C#N)cc2", "CCNCCCOc2ccc(Br)cc2", "CCN(C)CCCOc2ccccc2"]
    client, root, _, path = setup(project_client, data(tails))
    core = BASE.format(TRIPLE)
    job = good(client.post(path,json=dict(core=core,expected_head=None,check_cut_preference=True)))["job_id"]
    trial = wait_job(client, root, job)
    body = dict(expected_head=None, job_id=job, instruction=PARTIAL)
    report = good(client.post(path+"/assist", json=body))
    assert not report["selections"] and not report.get("preview_id")
    assert report["question_count"] == 1
    shared, = report["shared"]
    assert shared["atom"] == "醚氧" and set(shared["ids"]) == {"M0","M1","M2"}
    assert {choice["label"] for choice in shared["choices"]} == {"R6","R9"}
    for choice in shared["choices"]:
        for pick in choice["picks"]:
            family = next(f for f in trial["families"] if f["key"] == pick["family"])
            option = next(o for o in family["options"] if o["key"] == pick["option"])
            proposal = dict(classes=[1], assignments={key:option["assignments"][key] for key in pick["ids"]})
            assert check_preference(PARTIAL, core, proposal)[0] is True
        preview = good(client.post(path+"/preview",json={**body,"selections":choice["picks"]}))
        assert preview["strict"]["after"] == len(tails)
    assert not good(client.get(root))["project"]["head_id"]


def test_optional_direct_link_survives_reopen_without_text_and_can_be_withdrawn(project_client):
    client, root, _, path = setup(project_client, data(["-c2cc(Br)cc(C#N)c2", "-c2cc(Cl)cc(OC)c2"]))
    core = BASE.format(PAIR)
    job = good(client.post(path,json=dict(core=core,expected_head=None,check_cut_preference=True)))["job_id"]
    trial = wait_job(client, root, job)
    body = dict(expected_head=None, job_id=job, instruction=ARYL)
    report = good(client.post(path+"/assist",json=body))
    assert {key for pick in report["selections"] for key in pick["ids"]} == {"M0", "M1"}
    assert all(len(family["options"]) >= 3 for family in trial["families"])
    head = save(client,path,{**body,"selections":report["selections"]})
    body, trial = start(client,root,path,head,core)
    assert set(trial["undoable_ids"]) == {"M0","M1"}
    again = good(client.post(path+"/assist",json=body))
    assert {key for pick in again["selections"] for key in pick["ids"]} == {"M0", "M1"}
    remaining = [dict(pick, ids=["M1"]) for pick in again["selections"] if "M1" in pick["ids"]]
    head = save(client,path,{**body,"selections":remaining,"undo_ids":["M0"]})
    body, trial = start(client,root,path,head,core)
    assert trial["undoable_ids"] == ["M1"]
    again = good(client.post(path+"/assist",json=body))
    assert {key for pick in again["selections"] for key in pick["ids"]} == {"M1"}


@pytest.mark.parametrize("tail", ["Oc2ccccc2F", "CC2CCN(C)CC2", "Sc2ncc3cc(Cl)ccc3c2"])
def test_required_middle_ring_can_be_a_substituted_end_after_a_direct_link(tail):
    from markush.chemistry import direct_bond_type, molecule, split_linked_r_values
    from markush.stage1_drawing import catalog_version

    core = normalize_markush_smiles(BASE.format(TRIPLE))
    rows = import_csv(data([tail,"OCC"]), retain_unspecified=True)
    trial = catalog(dict(formula=dict(core=core),records=rows,protected=[],history={}))
    assert set(trial["auto"])=={"M0","M1"}
    trial = catalog(dict(formula=dict(core=core),records=rows[:1],protected=[],history={},check_cut_preference=True))
    assert catalog_version(dict(core=core)) != catalog_version(dict(core=BASE.format(PAIR)))
    assert not trial["auto"]
    family, = trial["families"]
    placements = set()
    for option in family["options"]:
        parts = option["assignments"]["M0"]
        assert rebuild(core,parts)==rows[0]["key"]
        values, _ = split_linked_r_values(parts)
        head, middle, end = [molecule(values[k]) for k in ("R17","R6","R9")]
        assert head.GetNumHeavyAtoms() and end.GetNumHeavyAtoms()
        if middle.GetRingInfo().NumRings():
            placements.add("middle")
        if direct_bond_type(middle) and end.GetRingInfo().NumRings():
            placements.add("end")
    assert placements=={"middle","end"}


@pytest.mark.parametrize("longer,shorter", [("OCF","OC"), ("Oc2ccc(OC)cc2","Oc2cccnc2"), ("NC2CCC(Cl)CC2","NC2CCCCC2")])
def test_shorter_peer_exposes_direct_link_but_cannot_decide_it(longer,shorter):
    from markush.chemistry import direct_bond_type, molecule, split_linked_r_values

    core = normalize_markush_smiles(BASE.format(TRIPLE))
    rows = import_csv(data([longer,shorter]),retain_unspecified=True)
    request = dict(formula=dict(core=core),records=rows,protected=[],history={})
    trial = catalog(request)
    options = next(f["options"] for f in trial["families"] if "M0" in f["ids"])
    assert "M0" not in trial["auto"] and "M0" in trial["cut_ids"]
    found = set()
    for option in options:
        parts = option["assignments"]["M0"]
        assert rebuild(core,parts)==rows[0]["key"]
        links,_ = split_linked_r_values(parts)
        found.add(bool(direct_bond_type(molecule(links["R6"]))))
        assert not option["suggested_ids"]
    assert found=={False,True}
