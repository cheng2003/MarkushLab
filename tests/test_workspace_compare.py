"""Synthetic structures only. Selection never narrows the final verification set."""
import pytest

from test_workspace_v2 import lab, post, upload, wait
from markush import workspace_proposals as tools


SAMPLES = """ID,SMILES
1,COc1ccc(F)cc1
10,CCOc1ccc(F)cc1
11,COc1cnc(F)cc1
20,CCOc1cnc(F)cc1
30,COc1ccc(F)cc1
40,bad_smiles
"""


def comparison(lab, sample=SAMPLES, size=3):
    client, root, _ = lab
    base = root+"/batches/"+upload(client, root, sample).json()["batch_id"]
    url = base+"/representatives"
    body = {"lines": list(range(2, 2+size)), "expected_head": None}
    scene = post(client, url+"/align", json=body)
    return client, root, url, {**body, "basis": scene["basis"]}, scene


def test_recommend_align_and_verify_every_input(lab):
    client, root, url, body, scene = comparison(lab)
    recommended = client.get(url).json()
    assert len(recommended["points"]) == 4 and not recommended["agent"]
    assert len(client.get(url+"?count=1").json()["points"]) == 1
    assert client.get(url+"?count=11").status_code == 400
    assert len(scene["views"]) == 3 and scene["views"][1]["options"] > 1
    assert all(i["image"].startswith("iVBOR") for i in scene["views"])
    assert {a["kind"] for a in scene["views"][0]["atoms"]} >= {"element", "chain", "common"}
    assert client.post(url+"/try", json={**body, "alternatives": {"3": 1}}).status_code == 409
    for lines in [[2, 2], [2, 7], [100]]:
        assert client.post(url+"/try", json={**body, "lines": lines}).status_code == 400
    result = post(client, url+"/try", json=body)
    best = result["proposals"][0]
    assert best["operation"] == "R+X" and best["parent"] and not best["lost"]
    assert set(best["matched"]) == {"1", "10", "11", "20", "30"}
    assert set(best["gained"]) == {"11", "20"}
    assert result["invalid"] == [7] and not client.get(root+"/workspace").json()["project"]["head_id"]


def test_strict_and_topological_ring_selection_survive_batch_drawing(lab):
    client, root, url, body, scene = comparison(lab)
    ring = scene["views"][0]["rings"][0]
    idx, = [int(i) for i, kind in scene["differences"].items() if kind == "element"]
    locked = {**body, "lock": ring}
    strict = post(client, url+"/try", json=locked)
    assert strict["rejected"] and all("X" not in p["operation"] for p in strict["proposals"])
    trial = post(client, url+"/try", json={**locked, "flexible": [idx]})
    first = trial["proposals"][0]
    assert len(first["matched"]) == 5 and first["pins"][0]["x_sites"] == 1
    sent = post(client, url.removesuffix("/representatives")+"/drawing", json={
        "expected_head": None, "pins": first["pins"], "core": first["group"]["core"],
        "atom_choices": first["group"]["atom_choices"]})
    job = wait(client, root+"/jobs/"+sent["job_id"])
    assert job["pins"] and len(job["auto"]) == 5
    assert client.post(url+"/try", json={**locked, "flexible": [999]}).status_code == 400
    assert client.post(url+"/try", json={**locked, "expected_head": "obsolete"}).status_code == 409


def test_progressive_link_and_terminal_branch_replay_whole_batch(lab):
    from markush.chemistry import import_csv
    from markush.workspace_compare import align, recommend, Selection, Experiment
    text = "ID,SMILES\n" + "".join(
        f"S{i:03d},{'C'*(1+i//13)}C(=O)N{'C'*(1+i%13)}Oc1ccc(F)cc1\n" for i in range(146))
    rows = import_csv(text.encode())
    selection = Selection(lines=[item["line"] for item in recommend(rows, 6)], expected_head=None)
    view, mols, maps = align(rows, selection, False)
    ring = mols[0].GetRingInfo().AtomRings()[0]
    body = Experiment(**selection.model_dump(), basis=view["basis"], lock=list(ring))
    result = tools.experiment(rows, body, view, mols, maps, lambda: False, budget=45)
    best = result["proposals"][0]
    assert best["parent"] and best["pins"] and not best["lost"] and len(best["matched"]) == 146
    assert len(best["labels"]) == 2


def test_atom_only_and_cut_on_single_reference(lab):
    client, root, url, body, scene = comparison(lab, size=1)
    item = scene["views"][0]
    bond = next(b for b in item["bonds"] if not b["ring"] and b["single"])
    result = post(client, url+"/try", json={**body, "selected": [bond["a"], bond["b"]], "operation": "cut"})
    assert any("10" in p["matched"] for p in result["proposals"])
    idx = next(a["i"] for a in item["atoms"] if a["symbol"] == "C" and a["h"] == 1)
    result = post(client, url+"/try", json={**body, "selected": [idx], "operation": "atom"})
    assert "1" in result["proposals"][0]["matched"]
    assert not result["proposals"][0]["ambiguous"]


def test_reject_out_of_catalog_model_output_and_keep_draft(lab, monkeypatch):
    client, root, url, body, scene = comparison(lab)
    calls = []
    monkeypatch.setattr(tools, "can_advise", lambda feature: feature == "representatives")

    def invalid(prompt, **kwargs):
        assert "COc1" not in prompt and "bad_smiles" not in prompt
        assert kwargs["before_send"]()
        calls.append(prompt)
        return '{"action":"alien","core":"C","reason":"invalid"}', {}

    monkeypatch.setattr(tools.workbuddy_sdk, "complete", invalid)
    result = post(client, url+"/try", json={**body, "use_model": True})
    assert len(calls) == 2 and result["agent"]["warning"] and result["proposals"]
    assert not client.get(root+"/workspace").json()["project"]["head_id"]


def test_model_repairs_unparseable_reply_and_resolves_only_current_trial(monkeypatch):
    monkeypatch.setattr(tools, "can_advise", lambda feature: feature == "representatives")
    answers = iter(["not JSON", '{"action":"A2","reason":"保留更长的骨架"}'])
    seen = []

    def answer(prompt, **kwargs):
        assert "internal-" not in prompt and "sample-id" not in prompt
        seen.append(prompt)
        return next(answers), {}

    monkeypatch.setattr(tools.workbuddy_sdk, "complete", answer)
    options = [dict(id="internal-"+str(i), operation="R", atoms=[1], matched=["sample-id"],
                    ambiguous=[], gained=[], lost=[], fixed=i, labels=["R"]) for i in [6, 8]]
    result = tools.rank_proposals(options, lambda: True)
    assert len(seen) == 2 and result["action"] == "internal-8"
    assert result["reason"] == "保留更长的骨架"


@pytest.mark.parametrize("op", ["length", "link"])
def test_internal_linker(op, lab):
    client, _, url, body, scene = comparison(lab, "ID,SMILES\nA,OCc1ccccc1\nB,OCCc1ccccc1\n", 1)
    idx, = [a["i"] for a in scene["views"][0]["atoms"] if a["symbol"] == "C" and a["h"] == 2]
    result = post(client, url+"/try", json={**body, "operation": op, "selected": [idx]})
    assert result["proposals"][0]["matched"] == ["A", "B"]


def test_agent_can_select_a_bound_second_move_never_a_raw_graph(lab, monkeypatch):
    import json
    client, root, url, body, scene = comparison(lab)
    monkeypatch.setattr(tools, "can_advise", lambda feature: feature == "representatives")
    sent = []
    def answer(prompt, **kwargs):
        assert kwargs["before_send"]()
        assert "COc1" not in prompt and "bad_smiles" not in prompt
        facts, _ = json.JSONDecoder().raw_decode(prompt.split("候选数据 ")[1])
        assert all(o["lost"] == 0 for o in facts)
        sent.append(facts)
        item = next(o for o in facts if o["operation"] == "R" and o["unique"] == 3
                    and any(n["operation"] == "X" for n in o["next"]))
        move = next(n["id"] for n in item["next"] if n["operation"] == "X")
        return json.dumps(dict(action=item["action"], reason="保留切口再核对环内位置",
                               next="unknown" if len(sent)==1 else move)), {}
    monkeypatch.setattr(tools.workbuddy_sdk, "complete", answer)
    result = post(client, url+"/try", json={**body, "use_model": True})
    assert len(sent) == 2
    agent = result["agent"]
    assert agent["next"].startswith("X") and set(agent["gained"]) == {"11", "20"}
    proposal = next(o for o in result["proposals"] if o["id"] == agent["action"])
    assert proposal["boundary"] and proposal["x_atoms"] and not proposal["lost_baseline"]
    assert not client.get(root+"/workspace").json()["project"]["head_id"]


def test_recommend_tracks_similarity_to_all_prior_picks():
    from markush.chemistry import import_csv
    from markush.workspace_compare import recommend
    # Four molecules with the same benzene Murcko scaffold: three close alkyl-ether
    # analogs plus two distinct substitution patterns (nitro-ester and sulfonamide).
    # Picking a 3rd representative must avoid the already-covered first cluster.
    text = (
        "ID,SMILES\n"
        "A1,CCCCCCCCOc1ccccc1\n"
        "A2,CCCCCCCCCOc1ccccc1\n"
        "A3,CCCCCCCCCCOc1ccccc1\n"
        "B1,O=[N+]([O-])c1ccc(C(=O)OC)cc1\n"
        "C1,NS(=O)(=O)c1ccc(Cl)c(F)c1\n"
    )
    rows = import_csv(text.encode())
    picks = [next(r["id"] for r in rows if r["line"] == p["line"]) for p in recommend(rows, 3)]
    assert len(picks) == 3
    assert sum(p.startswith("A") for p in picks) == 1
    assert {"B1", "C1"} <= set(picks)
