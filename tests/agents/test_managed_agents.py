import json
import queue
import time

import httpx
import pytest

from markush import review
from markush.app import create_app
from markush.managed_agents import (
    WorkBuddyAPIError, _access_token, _await_response, _create_session,
    _parse_suggestions, _text_delta, available,
)

from tests.support.stage_02 import create_reviewed_base
from tests.support.workflow import HEADERS, PASSWORD, good, login, upload


def test_workbuddy_response_parsing_and_text_deltas():
    expected = {"suggestions": [{"severity": "info", "text": "合成建议", "evidence_ids": []}]}
    assert _parse_suggestions("```json\n" + json.dumps(expected, ensure_ascii=False) + "\n```") == expected
    with pytest.raises(WorkBuddyAPIError):
        _parse_suggestions("not json")
    with pytest.raises(WorkBuddyAPIError):
        _parse_suggestions('{"suggestions":[]}')
    message = {"method": "session/update", "params": {"update": {
        "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "部分文本"},
    }}}
    assert _text_delta(message) == "部分文本"
    assert _text_delta({"method": "session/update", "params": {"update": {"sessionUpdate": "tool_call"}}}) == ""


def test_workbuddy_control_plane_auth_session_and_token():
    settings = {"api_base": "https://www.workbuddy.cn", "enterprise_id": "enterprise-test",
                "agent_id": "agent-test", "api_key": "ck_test.secret"}
    seen = []

    def handler(request):
        seen.append(request)
        if request.url.path.endswith("/sessions"):
            return httpx.Response(201, json={"code": 0, "data": {"sessionId": "session-test",
                "endpointSet": [{"endpointType": "PUBLIC", "url": "https://acp.workbuddy.cn/session-test"}]}})
        if request.url.path.endswith("/user-access-token"):
            return httpx.Response(201, json={"code": 0, "data": {"accessToken": "runtime-token"}})
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        session, endpoint = _create_session(client, settings)
        assert session == "session-test" and endpoint == "https://acp.workbuddy.cn/session-test"
        assert _access_token(client, settings) == "runtime-token"
    assert all(row.headers["Authorization"] == "Bearer ck_test.secret" for row in seen)
    assert seen[0].url.path == "/v2/enterprises/enterprise-test/managedagent/agents/agent-test/sessions"


def test_workbuddy_acp_collects_chunks_until_prompt_response():
    messages = queue.Queue()
    messages.put({"method": "session/update", "params": {"update": {
        "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "第一段"},
    }}})
    messages.put({"method": "session/update", "params": {"update": {
        "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "第二段"},
    }}})
    messages.put({"id": 3, "result": {"stopReason": "end_turn"}})
    chunks = []
    result = _await_response(messages, 3, time.monotonic() + 1, chunks)
    assert result["stopReason"] == "end_turn" and "".join(chunks) == "第一段第二段"


def test_workbuddy_availability_does_not_use_network(tmp_path, monkeypatch):
    for name in ("WORKBUDDY_API_KEY", "WORKBUDDY_ENTERPRISE_ID", "WORKBUDDY_AGENT_ID", "WORKBUDDY_API_BASE"):
        monkeypatch.delenv(name, raising=False)
    assert not available(tmp_path)
    (tmp_path / "workbuddy-managed-agent.json").write_text(
        '{"enterprise_id":"enterprise-test","agent_id":"agent-test"}', encoding="utf-8")
    monkeypatch.setenv("WORKBUDDY_API_KEY", "ck_test.secret")
    monkeypatch.setattr("markush.agents.providers.managed_agents.local_only", lambda: False)
    assert available(tmp_path)


def test_automatic_workbuddy_packet_saves_checked_opinion(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    app = create_app(tmp_path / "data")
    with create_app_client(app) as client:
        app.state.store.add_user("reviewer", PASSWORD)
        login(client, "reviewer")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "WorkBuddy 自动合成测试"}))["id"]
        _, revision = create_reviewed_base(client, project)
        case = upload(client, project, "case", "Claim 1. A synthetic pyridine compound.")
        evidence = good(client.get(project + f"/documents/{case}/evidence"))[0]["id"]
        monkeypatch.setattr(review, "workbuddy_api_available", lambda root: True)
        monkeypatch.setattr("markush.routes.workbuddy_api_available", lambda root: True)
        captured = {}

        def fake_request(prompt, data_root):
            captured["prompt"] = prompt
            captured["root"] = data_root
            return {"suggestions": [{"severity": "warning", "text": "请核对合成案例范围。",
                                     "evidence_ids": [evidence], "claim_id": "C1"}]}

        monkeypatch.setattr(review, "request_suggestions", fake_request)
        response = good(client.post(project + "/packets/auto", json={
            "task": "layering", "revision_id": revision, "evidence_ids": [evidence], "question": "核对分层",
        }))
        assert response["ids"] and captured["root"] == app.state.store.root
        assert "核对分层" in captured["prompt"] and evidence in captured["prompt"]
        detail = good(client.get(project))
        assert detail["workbuddy_api"]
        opinion = next(row for row in detail["opinions"] if row["id"] == response["ids"][0])
        assert opinion["source"] == "workbuddy_api" and opinion["status"] == "open"
        assert opinion["body"]["evidence_ids"] == [evidence]


def test_automatic_workbuddy_rejects_outside_evidence_and_upstream_errors(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    app = create_app(tmp_path / "data")
    with create_app_client(app) as client:
        app.state.store.add_user("reviewer", PASSWORD)
        login(client, "reviewer")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "WorkBuddy 异常合成测试"}))["id"]
        _, revision = create_reviewed_base(client, project)
        case = upload(client, project, "case", "Claim 1. A synthetic pyridine compound.")
        evidence = good(client.get(project + f"/documents/{case}/evidence"))[0]["id"]
        monkeypatch.setattr(review, "workbuddy_api_available", lambda root: True)
        body = {"task": "layering", "revision_id": revision, "evidence_ids": [evidence]}
        monkeypatch.setattr(review, "request_suggestions", lambda prompt, root: {"suggestions": [{
            "severity": "major", "text": "非法证据", "evidence_ids": ["outside"], "claim_id": "C1",
        }]})
        assert client.post(project + "/packets/auto", json=body).status_code == 400

        def fail(prompt, root):
            raise WorkBuddyAPIError("安全的上游错误")

        monkeypatch.setattr(review, "request_suggestions", fail)
        response = client.post(project + "/packets/auto", json=body)
        assert response.status_code == 502 and response.json()["detail"] == "安全的上游错误"
        assert good(client.get(project))["opinions"] == []


def create_app_client(app):
    from fastapi.testclient import TestClient
    return TestClient(app, headers=HEADERS)
