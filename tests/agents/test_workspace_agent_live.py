"""Opt-in provider checks on generated structures in temporary TestClient projects."""
import os
import time

import pytest

from markush import workbuddy_sdk
from tests.support.workspace_assignments import setup
from tests.support.workspace_compare import comparison, SAMPLES
from tests.support.workspace_review import save_first
from tests.support.workspace_v2 import lab, post


pytestmark = pytest.mark.skipif(
    os.getenv("MARKUSH_SYNTHETIC_ADVICE") != "1" or os.getenv("MARKUSH_LOCAL_ONLY") != "0",
    reason="Requires explicit approval for synthetic WorkBuddy calls",
)
EIGHT = "ID,SMILES\n" + "".join(f"sample{i},{s}\n" for i, s in enumerate([
    "COc1ccc(F)cc1", "CCOc1ccc(F)cc1", "COc1cnc(F)cc1", "CSc1ccc(F)cc1",
    "CCOc1cnc(F)cc1", "CSc1cnc(F)cc1", "CCSc1cnc(F)cc1", "CCSc1ccc(F)cc1"]))


@pytest.fixture
def online(lab, monkeypatch):
    client, root, _ = lab
    monkeypatch.setenv("MARKUSH_LOCAL_ONLY", "0")
    assert client.get("/api/me").json()["workspace_agents"] == {
        "representatives": True, "assignments": True, "merge": False, "examples": False}
    complete = workbuddy_sdk.complete
    times = []

    def measure(prompt, **kwargs):
        assert not any(token in prompt for token in (
            "COc1", "Cc1", "c2ccc", "sample", "P01", "bad_smiles", "[*:", "手绘通式", root.split("/")[-1]))
        start = time.monotonic()
        response = complete(prompt, **kwargs)
        times.append(round(time.monotonic() - start, 2))
        return response

    monkeypatch.setattr(workbuddy_sdk, "complete", measure)
    yield lab, times
    print("provider", workbuddy_sdk.MODEL, "seconds", times)


@pytest.mark.parametrize("data,count", [(SAMPLES, 3), (EIGHT, 4)], ids=["five", "eight"])
def test_representatives(online, data, count):
    ctx, times = online
    client, root, url, body, _ = comparison(ctx, data, count)
    assert client.get(url).json()["agent"]
    local = post(client, url+"/try", json=body)
    assert local["proposals"] and not times
    result = post(client, url+"/try", json=dict(body, use_model=True, rounds=3))
    hint = result["agent"]
    assert 1 <= len(times) <= 6 and hint["model"] == workbuddy_sdk.MODEL
    picked = next(o for o in result["proposals"] if o["id"] == hint["action"])
    assert picked["matched"] and not picked["lost_baseline"] and not picked["lost"]
    assert not client.get(root+"/workspace").json()["project"]["head_id"]
    print("matched", len(picked["matched"]), "best_local", max(len(o["matched"]) for o in local["proposals"]),
          "steps", len(hint.get("trace", [])), "reason", hint["reason"], "stopped", hint.get("stopped"))


def test_ambiguous_assignment(online):
    (client, root, _), times = online
    base, target = setup(client, root)
    url = base+"/workspace/assignments"
    packet = post(client, url, json=target)
    assert packet["agent"] and not times
    hint = post(client, url+"/advise", json=target)
    assert 1 <= len(times) <= 2 and hint["model"] == workbuddy_sdk.MODEL
    print("ambiguous", hint.get("defer", False), hint["reason"])
    assert hint.get("defer") or hint["action"] in [o["id"] for o in packet["choices"]]
    assert client.get(base+"/workspace/variables").json()["counts"]["ambiguous"] == 2
    assert client.get(root+"/workspace").json()["project"]["head_id"] == base.split("/")[-1]


def test_user_specified_cut(online):
    (client, root, _), times = online
    series = ("ID,SMILES\nP01,CC(=O)N1CCC(COc2ccc(F)cc2)CC1\n"
              "P02,CCC(=O)N1CCC(COc2ccc(F)cc2)CC1\nP03,CCOc1ccc(F)cc1\n")
    base = save_first(client, root, series, "[*:1]Oc1ccc(F)cc1")
    url = base+"/workspace/cuts"
    target = dict(line=2, slot="R1", group="手绘通式 1")
    packet = post(client, url, json=target)
    assert packet["agent"] and not times
    expected = next(c for c in packet["choices"] if c["left"]["rings"] and c["right"]["carbonyl"])
    hint = post(client, url+"/advise", json=dict(target, goal="split"))
    assert 1 <= len(times) <= 2 and hint["model"] == workbuddy_sdk.MODEL
    print("cut", hint["reason"])
    assert hint["action"] == expected["bond"] and hint["basis"] == packet["basis"]
    assert client.get(root+"/workspace").json()["project"]["head_id"] == base.split("/")[-1]
