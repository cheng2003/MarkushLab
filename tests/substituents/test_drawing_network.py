"""Regression of the preflight, full-graph guards and bounded AI-driven retry."""
from copy import deepcopy
import json

import pytest
from rdkit import Chem

from markush import network_advice, standalone_sites, workbuddy_sdk, workspace_advice
from markush.chem_sites import _verify_drawn_connections, validated_formula_smiles
from markush.chemistry import molecule, normalize_markush_smiles, rebuild, split_linked_r_values
from markush.network_check import ordered_search, priority_sites, search_order
from markush.stage1_drawing import catalog
from tests.support.stage_01 import project_client
from tests.support.workflow import good
from tests.support.stage1_drawing import setup, start, save
from tests.support.mixed_networks import MIX, SAMPLES, match, rows, bare


def payload(core=MIX):
    return dict(formula=dict(core=normalize_markush_smiles(core)), records=rows(SAMPLES), protected=[], history={})


def mock_ai(monkeypatch, *answers):
    monkeypatch.setattr(workspace_advice, "can_advise", lambda role: role == "assignments")
    monkeypatch.setattr(network_advice, "can_advise", workspace_advice.can_advise)
    prompts = []
    def reply(prompt, **kwargs):
        assert kwargs["before_send"]() and kwargs["retries"] == 0
        prompts.append(prompt)
        answer = answers[len(prompts)-1]
        if isinstance(answer, Exception):
            raise answer
        tool, group = answer
        return json.dumps(dict(group=group, tool=tool, reason="复核该组。")), {}
    monkeypatch.setattr(workbuddy_sdk, "complete", reply)
    return prompts


@pytest.mark.parametrize("core", ["[*:7][*:13].Fc1ccccc1[*:2]", "[*:7][*:13]"])
def test_detached_blocks_once_without_per_record_solver(core, monkeypatch):
    monkeypatch.setattr("markush.stage1_candidates.solve_rows", lambda *a: pytest.fail("must stop at preflight"))
    data = payload(core)
    data["records"] = rows([SAMPLES[0]]*434 + ["???"])
    data["protected"] = ["2"]
    trial = catalog(data)
    check = trial["network"]
    assert check["failures"] == {"drawing_blocked":433}
    assert check["blocked"] and trial["protected_ids"] == ["2"]
    assert trial["pending"][-1]["code"] == "invalid_input"
    assert len(trial["pending"]) == 434
    detached = check["groups"][0]
    assert detached["kind"] == "detached" and set(detached["labels"]) == {"R7", "R13"}
    assert {molecule(trial["core"]).GetAtomWithIdx(i).GetAtomMapNum() for i in detached["atoms"]} == {7,13}
    prompts = mock_ai(monkeypatch, ("inspect", "G1"))
    result = network_advice.advise_network(trial, data["records"], lambda:True)
    assert len(prompts) == 1 and "retry" not in result["steps"][0]


def test_order_labels_input_sequence_and_reversed_ports():
    core = MIX.replace("nc(", "[n:1]c(").replace("[*:2]", "[L1]").replace("[*:7]", "[*:56]")
    checked = validated_formula_smiles(molecule(normalize_markush_smiles(core)), x_sites=1)
    settings = dict(x_sites=1, atom_choices={"X1":["CH", "N"]})
    a = match(checked, SAMPLES, **settings)
    assert {"L1","R56","R13","R1","X1"} == {v for g in a["network"]["groups"] for v in g["labels"]}
    with ordered_search("rings"):
        b = match(checked, SAMPLES[::-1], **settings)
    assert list(a["auto"].values()) == list(b["auto"].values())[::-1]
    assert len(a["auto"]) == 3
    assert search_order.get() is None


def test_writer_preserves_sites_and_detects_wrong_endpoint():
    core = molecule(MIX)
    text = Chem.MolToSmiles(core)
    _verify_drawn_connections(core, text)
    with pytest.raises(ValueError, match="端点"):
        _verify_drawn_connections(core, text.replace("*:7", "*:48"))


def test_wrong_stereo_missing_port_isotopes_and_ambiguity():
    ring = "F[C@H]1CCCCC[*:24]CCCC(C[*:5][*:8])C1"
    r = match(ring, ["F[C@H]1CCCCCOCCCC(CCO)C1", "F[C@@H]1CCCCCOCCCC(CCO)C1"])
    assert r["auto_ids"] == ["1"] and r["pending"][0]["id"] == "2"
    tri = "Clc1nc([*:4][*:5])ccc1[*:27](c2ccncc2)c3ccoc3"
    assert not match(tri, ["Clc1nc(CO)ccc1Nc2ccncc2"])["auto"]
    aliphatic = "FC[*:29]C(Cl)C[*:7][*:13]"
    t = match(aliphatic, ["FC[18O]C(Cl)CCO","FCOC(Cl)CCCO"])
    assert t["auto_ids"] == ["1"] and "18O" in split_linked_r_values(t["auto"]["1"])[0]["R29"]
    assert t["families"][0]["ids"] == ["2"] and len(t["families"][0]["options"]) >= 2


def test_two_bridges_different_values_with_chain():
    core = "FC[*:32]C(Br)C[*:2]C(Cl)C[*:7][*:13]"
    t = match(core, ["FCNC(Br)COC(Cl)CCO"])
    linked = split_linked_r_values(t["auto"]["1"])[0]
    assert {k:bare(v) for k,v in linked.items()} == {"R2":"O", "R7":"C", "R13":"O", "R32":"N"}


def test_zero_candidate_api_two_turns_permissions_privacy_and_stale(project_client, monkeypatch):
    csv = ("id,SMILES\nsecret-id-9898,CCN\n").encode()
    client, root, _, path = setup(project_client, csv)
    body, trial = start(client,root,path,core=MIX.replace("[*:2]", "[L32]"))
    assert not trial["auto_ids"] and len(trial["pending"]) == 1
    url = path + "/network"
    req = dict(body,consent=True)
    monkeypatch.setattr(workspace_advice, "can_advise", lambda _:False)
    assert client.post(url,json=req).status_code == 403
    prompts = mock_ai(monkeypatch, ("rings","G1"), ("anchors","G2"))
    assert client.post(url,json=dict(req,consent=False)).status_code == 403
    assert client.post(url,json=dict(req,consent="true")).status_code == 422
    assert client.post(url,json=dict(req,expected_head="expired")).status_code == 409
    assert not prompts
    out = good(client.post(url,json=req))
    assert len(prompts) == 2 and len(out["steps"]) == 2
    assert all(s["tested"] == 1 and not s.get("retry") for s in out["steps"])
    assert all(token not in "".join(prompts) for token in ("secret-id-9898","CCN","L32","[*:", "R13", "R7"))
    assert "verified" in prompts[-1] and search_order.get() is None


def test_search_cap_local_trial_and_explicit_recalculation(monkeypatch):
    data = payload()
    data["protected"] = ["2"]
    monkeypatch.setattr(standalone_sites, "MAX_PORT_STATES", 2)
    trial = catalog(data)
    assert not trial["auto"] and trial["network"]["failures"] == {"search_limited":2}
    before = deepcopy(trial)
    mock_ai(monkeypatch, ("anchors","G1"))
    out = network_advice.advise_network(trial, data["records"], lambda:True)
    assert trial == before and search_order.get() is None and not priority_sites.get()
    step, = out["steps"]
    assert step["retry"] and step["added"] == 2
    fresh = catalog(dict(data, network_strategy=step["tool"], network_focus=step["group"]))
    assert fresh["auto_ids"] == ["1","3"] and fresh["protected_ids"] == ["2"]
    for key, values in fresh["auto"].items():
        assert rebuild(fresh["core"], values) == data["records"][int(key)-1]["key"]


def test_second_turn_timeout_uses_only_remaining_local_order(monkeypatch):
    data = payload()
    data["records"] = rows(["CCN"])
    t = catalog(data)
    mock_ai(monkeypatch, ("anchors","G1"), TimeoutError())
    s1, s2 = network_advice.advise_network(t, data["records"], lambda:True)["steps"]
    assert s1["tool"] == "anchors" and s2["tool"] == "rings" and s2["local"]
    assert s2["added"] == 0 and "retry" not in s2


def test_invalid_model_no_invented_tool_and_timeout(monkeypatch):
    data = payload()
    t = catalog(data)
    mock_ai(monkeypatch, ("shrink","G1"), ("anchors","G123"))
    assert "warning" in network_advice.advise_network(t,data["records"],lambda:True)
    prompts = mock_ai(monkeypatch, TimeoutError())
    assert "warning" in network_advice.advise_network(t,data["records"],lambda:False) and not prompts
    assert "warning" in network_advice.advise_network(t,data["records"],lambda:True)
    assert len(prompts) == 1 and t["auto_ids"] == ["1","2","3"]


def test_mixed_ambiguous_teaching_and_reopen(project_client):
    core = "FC[*:29]C(Cl)C[*:7][*:13]"
    client, root, _, path = setup(project_client, b"id,SMILES\nA,FCOC(Cl)CCCO\n")
    body, trial = start(client, root, path, core=core)
    family, = trial["families"]
    option = family["options"][0]
    parts = option["assignments"]["A"]
    assert "R29" in split_linked_r_values(parts)[0]
    selection = dict(family=family["key"], option=option["key"], ids=["A"])
    head = save(client, path, dict(body, selections=[selection]))
    _, again = start(client, root, path, head=head, core=core)
    assert any("A" in o["suggested_ids"] and o["assignments"]["A"] == parts
               for f in again["families"] for o in f["options"])
