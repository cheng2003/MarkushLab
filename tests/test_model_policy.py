import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from markush import candidate_comparison, deepseek_layering, linked_r_batch, managed_agents
from markush import model_policy, stage1_assist, workbuddy_sdk as sdk
from markush.app import create_app
from markush.chemistry import import_csv
from markush.total_formula import propose_total_formula


def test_local_only_disables_external_routes_even_with_keys(monkeypatch, tmp_path):
    for name in ("WORKBUDDY_API_KEYS", "WORKBUDDY_API_KEY", "DEEPSEEK_API_KEY",
                 "WORKBUDDY_ENTERPRISE_ID", "WORKBUDDY_AGENT_ID"):
        monkeypatch.setenv(name, "synthetic")
    monkeypatch.setenv("MARKUSH_LOCAL_ONLY", "1")

    def no_egress(*args, **kwargs):
        pytest.fail("attempted outbound call in local mode")

    monkeypatch.setattr(sdk, "_spawn", no_egress)
    monkeypatch.setattr(sdk, "_run_once", no_egress)
    monkeypatch.setattr(httpx, "post", no_egress)
    monkeypatch.setattr(httpx, "Client", no_egress)
    assert not sdk.api_keys() and not sdk.prepare("standard")
    assert not stage1_assist.available() and not linked_r_batch._ai_model_available()
    assert not managed_agents.available(tmp_path)
    assert candidate_comparison.compare_demo([], [], None)["status"] == "unavailable"
    with pytest.raises(sdk.WorkBuddySDKError, match="纯本地"):
        sdk.complete("synthetic")
    with pytest.raises(HTTPException):
        deepseek_layering.ask_deepseek("synthetic")
    with pytest.raises(managed_agents.WorkBuddyAPIError, match="纯本地"):
        managed_agents.request_suggestions("synthetic", tmp_path)
    rows = import_csv(b"id,SMILES\nA,N#Cc1ccc(F)cc1\nB,N#Cc1ccc(Cl)cc1\n")
    assert propose_total_formula(rows)["check"]["verified"] == 2


def test_local_policy_is_a_server_setting_not_a_request_switch(monkeypatch, tmp_path):
    monkeypatch.setenv("MARKUSH_LOCAL_ONLY", "on")
    app = create_app(tmp_path, local_preview=True, run_worker=False)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000),
                    headers={"X-Markush-Request": "1"}) as client:
        assert client.get("/api/me").json()["local_only"]
        assert client.post("/api/ai/prepare/standard?local_only=0").json() == {"ok": False}
    monkeypatch.setenv("MARKUSH_LOCAL_ONLY", "typo")
    assert model_policy.local_only()
    monkeypatch.setenv("MARKUSH_LOCAL_ONLY", "false")
    assert not model_policy.local_only()
