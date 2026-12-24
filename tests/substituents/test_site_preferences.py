"""Current visible site names must survive the local/model/local round trip."""
import json

import pytest

from markush import workbuddy_sdk
from markush.cut_preferences import check_preference, site_instruction, verify_interpretation
from tests.support.stage_01 import project_client
from tests.support.stage1_drawing import setup, start
from tests.support.workflow import good


@pytest.mark.parametrize("first,second", [("环A","环B"), ("Rb","Ra"), ("R2","R1"), ("R10","R1")])
def test_aliases_reach_the_same_anonymous_trial_and_return_visible_names(
        project_client, monkeypatch, tmp_path, first, second):
    (tmp_path/"instance"/"auto-linked-chain-ai").touch()
    prompts = []
    def respond(prompt, **kwargs):
        prompts.append(json.loads(prompt.splitlines()[-1]))
        if len(prompts) == 1:
            return '{"tool":"inspect","codes":["P1"]}', {}
        return '{"tool":"interpret","conditions":{"R1":"亚甲基","R2":"甲氧基"}}', {}

    monkeypatch.setattr(workbuddy_sdk, "api_keys", lambda: [])
    monkeypatch.setattr(workbuddy_sdk, "available", lambda: True)
    monkeypatch.setattr(workbuddy_sdk, "complete", respond)
    client, root, _, path = setup(project_client, b"id,SMILES\nprivate-id,COCc1ccccc1\n")
    core = f"c1ccc([*:1][*:2])cc1 |$;;;;{first};{second};;$|"
    body, drawing = start(client, root, path, core=core)
    assert drawing["site_labels"] == {"R1":first, "R2":second}
    local = good(client.post(path+"/assist", json=dict(body, instruction=f"{first}为亚甲基，{second}为甲氧基")))
    assert local["selections"] and local["preview_id"] and not local["follow_up"]
    body.update(instruction=f"{first}只取一个饱和碳，{second}接收剩余片段")
    prep = good(client.post(path+"/assist", json=body))
    assert not prompts and not prep["selections"] and prep["follow_up"]
    report = good(client.post(path+"/compare", json=dict(body, family=prep["follow_up"],
                                                         interpret=True, use_model=True)))
    assert len(prompts) == 2
    assert all(p["preferences"] == "R1只取一个饱和碳，R2接收剩余片段" for p in prompts)
    assert prompts[-1]["results"][0]["evidence"][0]["sites"] == ["R1","R2"]
    assert "private-id" not in str(prompts) and "examples" not in prompts[0]
    assert report["model_status"] == "interpreted" and report["preselected"] is None
    assert report["interpretation"]["conditions"] == {first:"亚甲基", second:"甲氧基"}
    assert report["history"][0]["evidence"][0]["sites"] == [first,second]
    entry = report["trials"][report["interpretation"]["trial"]-1]
    assert entry["proposal"]["picks"] == local["selections"]
    assert good(client.get(root))["project"]["head_id"] is None


@pytest.mark.parametrize("stale", ["R1", "R10", "环AA", "环Z", "Ra", "R 1", "环 A"])
def test_unmapped_names_never_resolve_to_a_hidden_port(stale):
    assert site_instruction(stale+"为亚甲基", {"R1":"环A", "R2":"环B"}) is None
    assert site_instruction("环A为亚甲基", {"R1":"环A", "R2":"环A"}) is None


def test_removing_aliases_does_not_reactivate_an_old_instruction():
    for name in ["环B", "R10", "Ra"]:
        assert site_instruction(name+"为乙基", {"R1":"R1"}) is None


def test_unmapped_name_does_not_start_an_external_call(project_client, monkeypatch):
    monkeypatch.setattr(workbuddy_sdk, "available", lambda: True)
    monkeypatch.setattr(workbuddy_sdk, "api_keys", lambda: [])
    monkeypatch.setattr(workbuddy_sdk, "complete", lambda *a,**kw: pytest.fail("stale site sent"))
    client, root, _, path = setup(project_client, b"id,SMILES\nA,COCc1ccccc1\n")
    body, drawing = start(client, root, path, core="c1ccc([环A][环B])cc1")
    body.update(instruction="R1为亚甲基")
    assert not good(client.post(path+"/assist", json=body))["follow_up"]
    report = good(client.post(path+"/compare", json=dict(body, family=drawing["families"][0]["key"], use_model=True)))
    assert report["model_status"] == "needs_input" and report["rounds"] == 0
    assert report["preselected"] is None and report["trials"]


def test_rejections_cite_the_displayed_name_and_no_dropped_or_wrong_direct_site():
    core = "Nc1ccc([*:9][*:4][*:7])cc1 |$;;;;;环A;环B;Ra;;$|"
    proposal = dict(classes=[{}], assignments={"A":["R4=O=C([*:1])[*:2]", "R7=CO[*:2]", "R9=C([*:1])[*:9]"]})
    match, reason = check_preference("环B为亚甲基", core, proposal)
    assert match is False and "环B" in reason and "R4" not in reason
    for conditions in ({"R9":"亚甲基"}, {"R4":"羰基"}, {"环B":"单键直连"}):
        with pytest.raises(ValueError):
            verify_interpretation(conditions, core, [], "环B不占原子")
