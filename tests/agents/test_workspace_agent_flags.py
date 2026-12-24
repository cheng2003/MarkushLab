"""Feature-level outbound gates, including direct calls from stale clients."""
from itertools import product
import json

import pytest

from markush import workspace_advice, workbuddy_sdk
from tests.support.workspace_assignments import setup
from tests.support.workspace_compare import comparison
from tests.support.workspace_manuscript import manuscript
from tests.support.workspace_review import save_first
from tests.support.workspace_v2 import lab, post
from tests.support.workspace_writing import fixed


KEYS = ("representatives", "assignments", "merge", "examples")


def configure(monkeypatch, *features):
    monkeypatch.setenv("MARKUSH_LOCAL_ONLY", "0")
    monkeypatch.setattr(workbuddy_sdk, "available", lambda: True)
    for name in KEYS:
        monkeypatch.setenv("MARKUSH_WORKSPACE_AGENT_" + name.upper(), "1" if name in features else "0")


@pytest.mark.parametrize("bits", list(product((False, True), repeat=4)))
def test_all_combinations(monkeypatch, bits):
    selected = dict(zip(KEYS, bits))
    configure(monkeypatch, *(name for name in KEYS if selected[name]))
    assert workspace_advice.capabilities() == selected
    monkeypatch.setenv("MARKUSH_LOCAL_ONLY", "1")
    assert not any(workspace_advice.capabilities().values())
    monkeypatch.setenv("MARKUSH_LOCAL_ONLY", "0")
    monkeypatch.setattr(workbuddy_sdk, "available", lambda: False)
    assert not any(workspace_advice.capabilities().values())


def test_unknown_missing_or_legacy_switch_never_enables(monkeypatch):
    configure(monkeypatch)
    monkeypatch.setenv("MARKUSH_WORKSPACE_AGENT", "1")
    monkeypatch.delenv("MARKUSH_WORKSPACE_AGENT_MERGE")
    monkeypatch.setenv("MARKUSH_WORKSPACE_AGENT_EXAMPLES", "yes")
    assert not workspace_advice.can_advise("unlisted")
    assert not any(workspace_advice.capabilities().values())


@pytest.fixture
def no_send(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Disabled feature or local action tried sending a model request")
    monkeypatch.setattr(workbuddy_sdk, "complete", unexpected)


def test_disabled_representative_even_if_assignment_on(lab, monkeypatch, no_send):
    configure(monkeypatch, "assignments")
    client, root, url, body, _ = comparison(lab)
    assert not client.get(url).json()["agent"]
    data = post(client, url+"/try", json=dict(body, use_model=True))
    assert data["agent"]["warning"] and data["proposals"]
    configure(monkeypatch, "representatives")
    assert client.get(url).json()["agent"]
    assert not post(client, url+"/try", json=body)["agent"]
    assert client.get(root+"/workspace").json()["project"]["head_id"] is None


def test_disabled_assignment_even_if_merge_on(lab, monkeypatch, no_send):
    configure(monkeypatch, "merge")
    client, root, _ = lab
    base, target = setup(client, root)
    url = base + "/workspace/assignments"
    assert not post(client, url, json=target)["agent"]
    assert post(client, url+"/advise", json=target)["warning"]
    assert client.get(base+"/workspace/variables").json()["counts"]["ambiguous"] == 2


def test_disabled_cut_even_if_other_features_on(lab, monkeypatch, no_send):
    configure(monkeypatch, "representatives", "merge", "examples")
    client, root, _ = lab
    base = save_first(client, root, "ID,SMILES\nP01,CC(=O)N1CCC(COc2ccc(F)cc2)CC1\nP02,CCOc1ccc(F)cc1\n",
                      "[*:1]Oc1ccc(F)cc1")
    url = base+"/workspace/cuts"
    target = dict(line=2, slot="R1", group="手绘通式 1")
    packet = post(client, url, json=target)
    assert packet["choices"] and not packet["agent"]
    assert post(client, url+"/advise", json=target)["warning"]
    assert client.post(url+"/advise", json=dict(target, feature="merge")).status_code == 422


def test_merge_separate_from_assignment(lab, monkeypatch, no_send):
    configure(monkeypatch, "representatives", "assignments")
    client, root, _ = lab
    assert client.get("/api/me").json()["workspace_agents"] == dict(zip(KEYS, (True, True, False, False)))
    base = fixed(client, root)
    url = base + "/workspace/merge"
    response = post(client, url, json={"use_model": True})
    assert response["choices"] and response["advice"]["warning"] and not response["agent"]
    configure(monkeypatch, "merge")
    assert post(client, url, json={})["advice"] is None
    monkeypatch.setattr(workbuddy_sdk, "complete", lambda *a, **k: (
        json.dumps(dict(action="A1", scope="one", reason="核对候选")), {}))
    response = post(client, url, json={"use_model": True})
    assert response["agent"] and response["advice"]["action"] == response["choices"][0]["id"]
    assert client.get(root+"/workspace").json()["project"]["head_id"] == base.split("/")[-1]


def test_examples_separate_and_never_inserted(lab, monkeypatch, no_send):
    configure(monkeypatch, "representatives", "assignments", "merge")
    client, root, _ = lab
    url, view = manuscript(client, root)
    column = next(c for c in view["variables"] if c["additions"])
    data = {"digest": view["digest"], "variable": column["key"]}
    assert not view["agent"]
    assert client.post(url+"/suggest", json=data).status_code == 409
    configure(monkeypatch, "examples")
    assert client.get(url).json()["agent"]
    monkeypatch.setattr(workbuddy_sdk, "complete", lambda *a, **k: (
        '{"indices":[0],"reason":"仅供比较"}', {}))
    assert post(client, url+"/suggest", json=data)["choices"] == column["additions"][:1]
    assert client.get(url).json()["blocks"] == view["blocks"]
