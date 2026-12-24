"""Private runner protocol, cancellation and queueing without a network or a real key."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import shutil
from time import monotonic, sleep

import pytest

from markush import ai_preview, workbuddy_sdk as sdk


def until(check):
    end = monotonic()+5
    while not check():
        assert monotonic() < end
        sleep(0.02)


@pytest.fixture
def runner(tmp_path, monkeypatch):
    if not shutil.which("node"):
        pytest.skip("Node is optional on offline workstations")
    node = tmp_path / "fake.mjs"
    node.write_text("""
        import {createInterface} from 'node:readline'
        const put = row => console.log(JSON.stringify(row))
        const notes = createInterface({input:process.stdin})
        const folder=process.env.TEMP
        if (process.env.OPENAI_API_KEY || process.env.WORKBUDDY_API_KEY) process.exit(1)
        put({stage:'ready'})
        let turn=0
        for await(const line of notes) {
          const {prompt}=JSON.parse(line)
          put({stage:'waiting'})
          put({stage:'analyzing'})
          if(prompt==='hang') {setInterval(()=>{},10000);break}
          if(prompt==='eof') process.exit(1)
          put({model:process.env.MARKUSH_STAGE1_SDK_MODEL,turn:++turn,output:JSON.stringify({prompt,folder})})
        }
    """, encoding="utf8")
    monkeypatch.setattr(sdk, "SESSION_RUNNER", node)
    monkeypatch.setattr(sdk, "RUNNER", node)
    # Only the synthetic stdin/stdout Node protocol is reachable in this fixture.
    monkeypatch.setattr(sdk, "local_only", lambda: False)
    monkeypatch.setattr(sdk, "available", lambda: True)
    monkeypatch.setenv("WORKBUDDY_API_KEY", "fake")
    monkeypatch.delenv("WORKBUDDY_API_KEYS", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "not-shared")
    monkeypatch.setenv("MARKUSH_WORKBUDDY_PREWARM", "1")
    monkeypatch.setenv("MARKUSH_WORKBUDDY_CONCURRENCY", "2")
    sdk.close_idle()
    spawned = []
    start = sdk._spawn
    def track(*args):
        child = start(*args)
        spawned.append(child)
        return child
    monkeypatch.setattr(sdk, "_spawn", track)
    yield spawned
    sdk.close_idle()
    assert not sdk.queue_status()["active"] and not sdk.queue_status()["waiting"]
    assert all(r.process.poll() is not None and not r.reader.is_alive() for r in spawned)


def test_empty_pool_is_bounded_exclusive_and_never_recycles_used_runners(runner):
    assert not sdk.prepare("custom")
    assert sdk.prepare("standard") and sdk.prepare("standard") and sdk.prepare("chain")
    assert not sdk.prepare("image")
    assert len(runner) == 2 and not sdk.queue_status()["active"]
    assert runner[0].ready.wait(5)
    assert runner[0].writer is None
    with ThreadPoolExecutor(2) as executor:
        results = list(executor.map(lambda q: sdk.complete(q, profile="standard"), ["alpha", "beta"]))
    assert sorted(meta["warm"] for _, meta in results) == [False, True]
    assert len(runner) == 3
    received = [json.loads(raw) for raw, _ in results]
    assert [x["prompt"] for x in received] == ["alpha", "beta"]
    assert len({x["folder"] for x in received}) == 2
    assert all(not Path(x["folder"]).exists() for x in received)
    assert set(sdk._IDLE) == {"chain"}


def test_expiry_key_rotation_and_prewarm_switch(runner, monkeypatch):
    assert sdk.prepare("standard")
    monkeypatch.setenv("WORKBUDDY_API_KEY", "other")
    _, meta = sdk.complete("test", profile="standard")
    assert not meta["prepared"] and len(runner) == 2
    monkeypatch.setattr(sdk, "_IDLE_SECONDS", 0.1)
    assert sdk.prepare("chain")
    until(lambda: runner[-1].process.poll() is not None)
    assert not sdk._IDLE
    monkeypatch.setenv("MARKUSH_WORKBUDDY_PREWARM", "0")
    assert not sdk.prepare("layout")


def test_broken_blank_may_restart_but_delivered_prompt_is_never_retried(runner):
    assert sdk.prepare("standard")
    child = runner[0]
    child.process.kill()
    child.process.wait(timeout=3)
    with pytest.raises(sdk.WorkBuddySDKError):
        sdk.complete("eof", profile="standard")
    assert len(runner) == 2


def test_comparison_spawn_error_keeps_private_channel_and_releases_slot(runner, monkeypatch):
    from markush.chain_session import comparison_channel

    def broken(*args):
        raise OSError()

    monkeypatch.setattr(sdk, "_spawn", broken)
    deadline = monotonic() + 2
    with comparison_channel(True, deadline) as channel:
        assert channel is not None and not sdk.queue_status()["active"]
        with pytest.raises(sdk.WorkBuddySDKError):
            channel.complete("test", deadline=deadline, timeout=1)
    assert not sdk.queue_status()["active"] and not runner


def task(state):
    with ai_preview.bind(state):
        sdk.complete("hang", profile="standard", timeout=10)


def test_cancel_running_and_queued_requests_independently(runner, monkeypatch):
    monkeypatch.setenv("MARKUSH_WORKBUDDY_CONCURRENCY", "1")
    one, two = ai_preview.Preview(), ai_preview.Preview()
    with ThreadPoolExecutor(2) as executor:
        active = executor.submit(task, one)
        until(lambda: one.stage == "analyzing")
        assert not sdk.prepare("chain")
        queued = executor.submit(task, two)
        until(lambda: two.stage == "queued")
        two.stopped.set()
        with pytest.raises(ai_preview.PreviewCancelled):
            queued.result(timeout=2)
        assert sdk.queue_status()["active"] == 1 and not sdk.queue_status()["waiting"]
        assert len(runner) == 1 and runner[0].process.poll() is None
        one.stopped.set()
        with pytest.raises(ai_preview.PreviewCancelled):
            active.result(timeout=3)
    assert runner[0].process.poll() is not None


def test_deadline_covers_initialization_and_pending_generation(runner):
    with pytest.raises(sdk.WorkBuddySDKError, match="超时"):
        sdk.complete("hang", profile="standard", timeout=0.25)
    assert len(runner) == 1
    assert runner[0].process.poll() is not None


def test_custom_system_or_thinking_never_claims_an_incompatible_session(runner):
    for kwargs in (dict(system_prompt="custom"),dict(thinking="disabled"),dict(model="other")):
        with pytest.raises(sdk.WorkBuddySDKError):
            sdk.complete("test", profile="standard", **kwargs)
    assert not runner
