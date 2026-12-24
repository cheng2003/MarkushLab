"""Persistence, bounded progress and incomplete evidence on a real temporary database."""
from contextlib import contextmanager

from fastapi.testclient import TestClient
import pytest

from markush import scope_progress, stage1_scope
from markush.app import create_app
from tests.support.scope_progress_adversarial import advance, partial, token
from tests.support.stage_01 import project_client
from tests.support.workflow import HEADERS, good, login


def test_restart_retains_proofs_and_rejects_stale_writes(monkeypatch, tmp_path):
    with contextmanager(project_client.__wrapped__)(tmp_path) as initial:
        client,_,_,url=partial(initial,monkeypatch)
        stale=token(client,url)
        first=advance(client,url)
        assert first["resumable"] and first["progress"]["proofs"]==5
    with TestClient(create_app(tmp_path/"instance"),headers=HEADERS) as fresh:
        login(fresh,"reviewer")
        assert fresh.post(url+"/scope/continue",json=stale).status_code==409
        current=token(fresh,url)
        assert fresh.post(url+"/scope/continue",json=dict(current,products={"fake":"Br"})).status_code==422
        second=advance(fresh,url)
        assert second["progress"]["proofs"]==10 and second["progress"]["reused"]>=5
        assert second["checked"]>=first["checked"] and second["extras"]>=first["extras"]
        assert token(fresh,url)["expected_result_digest"]==second["result_digest"]
        assert advance(fresh,url)["resumable"]
        assert advance(fresh,url)["complete"]
        assert not good(fresh.get(url))["can_continue_scope"]


@pytest.mark.parametrize("capacity", [6,16])
def test_capacity_is_checked_before_new_work_only(project_client,monkeypatch,capacity):
    client,_,_,url=partial(project_client,monkeypatch)
    monkeypatch.setattr(scope_progress,"MAX_PROOFS",capacity)
    for _ in range(5):
        step=advance(client,url)
        if not step["resumable"]:
            break
    assert step["progress"]["proofs"]==capacity
    assert not step["resumable"] and step["complete"]==(capacity==16)
    assert ("capacity" in step["stop_reasons"])==(capacity==6)
    result=good(client.get(url))["job"]["result"]
    assert result["validation"]["status"]==("expanded" if capacity==16 else "partial")
    assert client.post(url+"/scope/continue",json=token(client,url)).status_code==409


def test_byte_limit_leaves_last_successful_slice_unchanged(project_client,monkeypatch):
    client,_,_,url=partial(project_client,monkeypatch)
    first=advance(client,url)
    before=token(client,url)
    monkeypatch.setattr(scope_progress,"MAX_BYTES",1)
    rejected=client.post(url+"/scope/continue",json=before)
    assert rejected.status_code==409 and "容量" in rejected.text
    assert token(client,url)==before
    assert good(client.get(url))["job"]["result"]["draft_scope"]["continuation"]==first["progress"]


def test_rebuild_failure_in_a_later_slice_cannot_be_counted_as_an_exclusion(project_client,monkeypatch):
    client,_,_,url=partial(project_client,monkeypatch)
    first=advance(client,url)
    def interrupted(*args,**kwargs):
        raise RuntimeError("synthetic interruption")
    monkeypatch.setattr(stage1_scope,"rebuild",interrupted)
    step=advance(client,url)
    assert not step["complete"] and not step["resumable"]
    assert step["progress"]["proofs"]==first["progress"]["proofs"]
    result=good(client.get(url))["job"]["result"]
    scope=result["draft_scope"]
    assert scope["failed_combinations"] and not scope["excluded_combinations"]
    assert scope["extra_count"]==first["extras"] and scope["checked_combinations"]==first["checked"]
    assert result["validation"]["status"]!="verified"
