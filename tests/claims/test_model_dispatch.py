"""Offline, final-recipient checks for material already loaded into prompts."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import math
from time import monotonic
from queue import Queue
from threading import Event
from types import SimpleNamespace

from fastapi.testclient import TestClient
import httpx
import pytest

from markush.agents.providers import deepseek_layering as ds
from markush.agents.providers import managed_agents as managed
from markush.agents.providers import workbuddy_sdk as sdk
from markush.agents.providers.workbuddy_process import Runner
from markush.app import create_app
from markush.chemistry import molecule
from markush.linked_r_batch import linked_r_chain
from tests.support.workflow import GROUP, HEADERS, PASSWORD, good, login, pdf

REAL_RUN_ONCE = sdk._run_once
MARK = "ONLYSHARED903"
ROUTES = {
    "job": "/layering/upper?background=true",
    "upper": "/layering/upper",
    "auto": "/layering/auto",
    "packet": "/packets/auto",
    "generate": "/layering/generate",
}


@pytest.fixture
def lab(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("unexpected outbound operation")

    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    monkeypatch.setenv("MARKUSH_LOCAL_ONLY", "1")
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(sdk, "Runner", forbidden)
    monkeypatch.setattr(sdk, "_run_once", forbidden)
    app = create_app(tmp_path, run_worker=False)
    with TestClient(app, headers=HEADERS) as client:
        store = app.state.store
        actor = store.add_user("operator", PASSWORD)
        login(client, "operator")
        a, b = [good(client.post("/api/projects", json={"name": name}))["id"] for name in ("A", "B")]
        root = "/api/projects/" + a

        def save(data, group):
            batch = good(
                client.post(
                    root + "/imports?start=validate_only",
                    files={"file": ("rows.csv", data)},
                )
            )
            result = good(
                client.post(
                    root + "/revisions",
                    json={
                        "stage": 1,
                        "batch_id": batch["batch_id"],
                        "title": "test",
                        "groups": [group],
                        "write_combination_limits": group is GROUP,
                    },
                )
            )
            assert app.state.worker.once()
            return result["revision_id"]

        def query(sql, *args):
            with store.connection(write=True) as db:
                return db.execute(sql, args).fetchall()

        yield SimpleNamespace(
            client=client,
            store=store,
            root=root,
            save=save,
            query=query,
            a=a,
            b=b,
            actor=actor,
            worker=app.state.worker,
            sent=[],
        )


@pytest.fixture
def materials(lab):
    return prepared_materials(lab)


def prepared_materials(x, *, title_prefix=""):
    x.head = x.save(b"id,SMILES\n1,Fc1nccc(C)c1\n2,Fc1nccc(CC)c1\n3,Clc1nccc(C)c1\n", GROUP)
    return attach_materials(x, title_prefix=title_prefix)


def attach_materials(x, title_prefix=""):
    good(x.client.post(x.root + "/revisions/" + x.head + "/review", json={}))
    source = "/api/projects/" + x.b
    for url, kind, marker in (
        (source, "case", MARK),
        (x.root, "support", "ONLYSUPPORT908"),
    ):
        doc = good(
            x.client.post(
                url + "/documents",
                data={"kind": kind, "title": title_prefix + kind},
                files={
                    "file": (
                        "source.pdf",
                        pdf("Claim 1. R1 is selected from C1-C3 alkoxy. " + marker),
                        "application/pdf",
                    )
                },
            )
        )["document_id"]
        assert x.worker.once()
        if kind == "case":
            good(x.client.put(source + "/documents/" + doc + "/share?shared=true"))
            x.doc = doc
        ref = good(x.client.get(x.root + "/documents/" + doc + "/evidence"))[0]
        assert marker in ref["excerpt"]
        setattr(x, kind, ref["id"])
    return x


def change(x, action):
    if action == "unshare":
        x.query("UPDATE documents SET shared=0 WHERE id=?", x.doc)
    elif action in ("delete", "source"):
        x.query(
            "UPDATE projects SET deleted_at=1 WHERE id=?",
            x.a if action == "delete" else x.b,
        )
    elif action == "member":
        x.query("DELETE FROM members WHERE project_id=? AND user_id=?", x.a, x.actor)
    elif action == "head":
        x.query("UPDATE projects SET head_id=NULL WHERE id=?", x.a)
    elif action == "batch":
        x.query("UPDATE projects SET batch_id=NULL WHERE id=?", x.a)
    elif action == "review":
        x.query("UPDATE revisions SET reviewed_at=NULL WHERE id=?", x.head)
    elif action == "support":
        x.query("UPDATE evidence SET superseded=1 WHERE id=?", x.support)
    elif action == "replace":
        x.query("UPDATE evidence SET excerpt='different' WHERE id=?", x.case)
    elif action == "document":
        x.query("UPDATE documents SET sha256=? WHERE id=?", "1" * 64, x.doc)
    elif action == "role":
        x.query("UPDATE users SET admin=0 WHERE id=?", x.actor)
    else:
        assert action == "ok"


def request(x, route):
    body = {"revision_id": x.head}
    if route not in ("upper", "job"):
        body.update(task="layering", evidence_ids=[x.case, x.support])
    r = x.client.post(x.root + ROUTES[route], json=body)
    if route == "job":
        job = good(r)["job_id"]
        assert x.worker.once(assisted=True)
        return x.query("SELECT status FROM jobs WHERE id=?", job)[0][0]
    return r.status_code


def reply(x):
    if getattr(x, "prior", False):
        return {
            "suggestions": [
                {
                    "severity": "info",
                    "text": "test",
                    "claim_id": "C1",
                    "evidence_ids": [x.case],
                }
            ]
        }
    if hasattr(x, "candidate"):
        return {"suggestions": [{"severity": "info", "text": "test", "candidate_id": x.candidate}]}
    return {
        "suggestions": [
            {
                "severity": "info",
                "text": "test",
                "claim_id": "C1",
                "evidence_ids": [x.case],
                "layering": {"observed_dependent": True},
            }
        ]
    }


def managed_client(x, monkeypatch, at_prompt, received=lambda: None, *, response=None):
    original = managed._rpc_post
    queue = None

    def rpc(client, endpoint, token, connection, request, messages):
        nonlocal queue
        queue = messages
        if request["method"] == "session/prompt":
            at_prompt()
        return original(client, endpoint, token, connection, request, messages)

    class Client:
        def __init__(self, **options):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        @contextmanager
        def stream(self, *args, **kwargs):
            yield SimpleNamespace(
                headers={"Acp-Connection-Id": "synthetic"},
                is_error=False,
                status_code=200,
            )

        def post(self, url, *, headers, json):
            if json["method"] == "session/prompt":
                x.sent.append(json["params"]["prompt"][0]["text"])
                received()
                queue.put(
                    {
                        "method": "session/update",
                        "params": {
                            "update": {
                                "sessionUpdate": "agent_message_chunk",
                                "content": {"type": "text", "text": encode(reply(x) if response is None else response)},
                            }
                        },
                    }
                )
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": json["id"], "result": {}})

    encode = json.dumps
    monkeypatch.setattr(managed, "_checked_settings", lambda _: {"timeout": 5})
    monkeypatch.setattr(managed, "_create_session", lambda *_: ("session", "https://example.invalid"))
    monkeypatch.setattr(managed, "_access_token", lambda *_: "test")
    monkeypatch.setattr(managed, "local_only", lambda: False)
    monkeypatch.setattr(managed, "_sse_messages", lambda *_: None)
    monkeypatch.setattr(managed, "_rpc_post", rpc)
    monkeypatch.setattr(
        managed,
        "httpx",
        SimpleNamespace(Client=Client, Timeout=httpx.Timeout, HTTPError=httpx.HTTPError),
    )


@pytest.mark.parametrize("route", ["job", "upper", "auto", "packet"])
@pytest.mark.parametrize(
    "action",
    [
        "ok",
        "unshare",
        "delete",
        "source",
        "member",
        "batch",
        "head",
        "review",
        "replace",
        "support",
        "document",
        "role",
    ],
)
def test_loaded_prompt_checked_at_rpc_post(materials, monkeypatch, route, action):
    x = materials
    if action == "role":
        x.query("UPDATE users SET admin=1 WHERE id=?", x.actor)
        monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "admin")
        login(x.client, "operator")
    reached = []

    def mutate():
        reached.append(True)
        change(x, action)

    managed_client(x, monkeypatch, mutate)
    status = request(x, route)
    assert reached == [True]
    assert len(x.sent) == int(action == "ok")
    if x.sent:
        assert x.case in x.sent[0] and MARK in x.sent[0] and "ONLYSUPPORT908" in x.sent[0]
    assert status in ((201, "done") if action == "ok" else (403, 404, 409, "failed", "cancelled"))
    assert len(x.query("SELECT id FROM opinions")) == int(action == "ok")
    assert len(x.query("SELECT id FROM packets")) == int(action == "ok" or route in ("packet", "auto"))
    assert len(x.query("SELECT id FROM revisions")) == 1


@pytest.mark.parametrize("route", ["job", "upper", "auto", "packet"])
def test_after_delivery_changed_material_not_published(materials, monkeypatch, route):
    x = materials
    managed_client(x, monkeypatch, lambda: None, lambda: change(x, "support"))
    status = request(x, route)
    assert len(x.sent) == 1 and "ONLYSUPPORT908" in x.sent[0]
    assert status in (404, 409, "failed")
    assert not x.query("SELECT id FROM opinions")


def sdk_only(monkeypatch):
    monkeypatch.setattr(sdk, "local_only", lambda: False)
    monkeypatch.setattr(sdk, "available", lambda: True)
    monkeypatch.setattr(sdk, "api_keys", lambda: ["synthetic"])
    monkeypatch.setattr(sdk, "shutil", SimpleNamespace(which=lambda _: "fake"))
    monkeypatch.setattr(sdk, "max_concurrency", lambda: 1)
    monkeypatch.setattr(sdk, "GATE", sdk.PriorityGate())


@pytest.mark.parametrize("route", ["upper", "job"])
def test_upper_sdk_uses_real_timeout_argument(materials, monkeypatch, route):
    x = materials
    sdk_only(monkeypatch)

    def accept(node, key, model, prompt, system, timeout, images, thinking, guard, deadline):
        assert math.isfinite(timeout) and timeout > 0
        assert deadline is not None
        x.sent.append(prompt)
        return (json.dumps(reply(x)), {"model": model}), None

    monkeypatch.setattr(sdk, "_run_once", accept)
    assert request(x, route) == (201 if route == "upper" else "done")
    assert len(x.sent) == 1 and MARK in x.sent[0]
    assert len(x.query("SELECT id FROM opinions")) == 1


@pytest.mark.parametrize("timeout", [None, 7.5, 0, -1, float("inf"), float("nan"), True, "10"])
def test_sdk_accepts_only_finite_positive_timeout_or_default(monkeypatch, timeout):
    sdk_only(monkeypatch)
    sent = []

    def accept(*args):
        sent.append(args[5])
        return (json.dumps({"ok": True}), {}), None

    monkeypatch.setattr(sdk, "_run_once", accept)
    if timeout is None or timeout == 7.5:
        sdk.complete("synthetic", timeout=timeout)
        assert sent == [240 if timeout is None else timeout]
    else:
        with pytest.raises(sdk.WorkBuddySDKError):
            sdk.complete("synthetic", timeout=timeout)
        assert sent == []


@pytest.mark.parametrize("event", ["timeout", "unshare"])
def test_upper_sdk_wait_stops_before_runner(materials, monkeypatch, event):
    x = materials
    sdk_only(monkeypatch)
    gate = sdk.GATE
    waiting = Event()
    wait = gate._cond.wait
    offset = 0
    monkeypatch.setattr(sdk, "time", SimpleNamespace(monotonic=lambda: monotonic() + offset, sleep=sdk.time.sleep))

    def observe(*args, **kwargs):
        waiting.set()
        return wait(*args, **kwargs)

    monkeypatch.setattr(gate._cond, "wait", observe)
    # The lab's default runner substitute fails as soon as any delivery is attempted.
    with ThreadPoolExecutor(1) as pool:
        with gate.slot():
            answer = pool.submit(request, x, "job")
            assert waiting.wait(10)
            assert gate.status()["waiting"] == 1
            if event == "timeout":
                offset = 300
                with gate._cond:
                    gate._cond.notify_all()
            else:
                change(x, "unshare")
        assert answer.result(timeout=15) == ("done" if event == "timeout" else "failed")
    assert gate.status()["active"] == gate.status()["waiting"] == 0
    if event == "timeout":
        opinion = x.query("SELECT source,body FROM opinions")[0]
        assert opinion["source"] == "program"
        assert "调用失败" in json.loads(opinion["body"])["upper_draft"]["notice"]
    else:
        assert not x.query("SELECT id FROM opinions")


@pytest.mark.parametrize("fault", ["audit", "finish"])
def test_upper_job_terminal_write_is_atomic(materials, monkeypatch, fault):
    x = materials
    managed_client(x, monkeypatch, lambda: None)
    when = {
        "audit": "BEFORE INSERT ON audit WHEN NEW.action='upper_layering.generate'",
        "finish": "BEFORE UPDATE OF status ON jobs WHEN OLD.status='running' AND NEW.status='done'",
    }[fault]
    x.query(f"CREATE TRIGGER synthetic_failure {when} BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END")
    url = x.root + ROUTES["job"]
    body = {"revision_id": x.head}
    job = good(x.client.post(url, json=body))["job_id"]
    assert good(x.client.post(url, json=body)) == {"job_id": job, "status": "queued"}
    assert x.worker.once(assisted=True)
    failed = good(x.client.get(f"{x.root}/jobs/{job}"))
    assert failed["status"] == "failed"
    assert not failed["result"]
    assert not x.query("SELECT id FROM packets")
    assert not x.query("SELECT id FROM opinions")
    assert not x.query("SELECT target FROM audit WHERE action='upper_layering.generate'")
    assert x.client.post(f"{x.root}/jobs/{job}/retry").status_code == 409
    x.query("DROP TRIGGER synthetic_failure")
    assert good(x.client.post(url, json=body))["job_id"] == job
    assert x.worker.once(assisted=True)
    done = good(x.client.get(f"{x.root}/jobs/{job}"))
    assert done["status"] == "done"
    assert len(x.sent) == 2
    assert len(x.query("SELECT id FROM packets")) == 1
    assert [tuple(row) for row in x.query("SELECT id FROM opinions")] == [(done["result"]["ids"][0],)]
    (opinion,) = good(x.client.get(x.root))["opinions"]
    assert opinion["opinion_token"] == done["result"]["opinion_token"]
    assert [row[0] for row in x.query("SELECT target FROM audit WHERE action='upper_layering.generate'")] == done["result"]["ids"]
    assert len(x.query("SELECT id FROM revisions")) == 1


@pytest.mark.parametrize("event", ["replay", "batch", "unshare"])
def test_upper_job_publication_fences_are_checked_at_completion(materials, monkeypatch, event):
    x = materials
    managed_client(x, monkeypatch, lambda: None)
    complete = x.worker._complete
    executions = []

    def at_completion(row, payload, timing, output):
        executions.append((row, payload, timing, output))
        assert x.query("SELECT status FROM jobs WHERE id=?", row["id"])[0][0] == "running"
        assert not x.query("SELECT id FROM opinions")
        if event != "replay":
            change(x, event)
        complete(row, payload, timing, output)
        if event == "replay":
            raise RuntimeError("synthetic interruption after commit")

    monkeypatch.setattr(x.worker, "_complete", at_completion)
    status = request(x, "job")
    assert len(x.sent) == 1
    assert status == ("done" if event == "replay" else "failed")
    if event == "replay":
        complete(*executions[0])
    assert len(x.query("SELECT id FROM packets")) == int(event == "replay")
    assert len(x.query("SELECT id FROM opinions")) == int(event == "replay")
    assert len(x.query("SELECT id FROM revisions")) == 1


def test_upper_job_old_execution_cannot_finish_or_fail_reconfirmed_task(materials, monkeypatch):
    x = materials
    managed_client(x, monkeypatch, lambda: None)
    complete = x.worker._complete
    url = x.root + ROUTES["job"]
    body = {"revision_id": x.head}
    job = good(x.client.post(url, json=body))["job_id"]

    def at_completion(row, payload, timing, output):
        assert good(x.client.post(url, json=body)) == {"job_id": job, "status": "running"}
        x.worker._fail(row, timing, ValueError("synthetic failure before commit"))
        assert good(x.client.post(url, json=body))["job_id"] == job
        newer, _, _ = x.worker._claim(False, True)
        assert newer["id"] == job and newer["payload"] != row["payload"]
        complete(row, payload, timing, output)
        x.worker._fail(row, timing, ValueError("late failure from the old execution"))
        assert good(x.client.get(f"{x.root}/jobs/{job}"))["status"] == "running"
        assert not x.query("SELECT id FROM opinions")
        x.query("UPDATE jobs SET status='queued' WHERE id=?", job)

    with monkeypatch.context() as patch:
        patch.setattr(x.worker, "_complete", at_completion)
        assert x.worker.once(assisted=True)
    assert x.worker.once(assisted=True)
    assert good(x.client.get(f"{x.root}/jobs/{job}"))["status"] == "done"
    assert len(x.query("SELECT id FROM opinions")) == 1
    assert good(x.client.post(url, json=body)) == {"job_id": job, "status": "queued"}
    assert x.worker.once(assisted=True)
    assert len(x.query("SELECT id FROM opinions")) == 2
    assert len(x.query("SELECT id FROM packets")) == 2
    assert len(x.query("SELECT target FROM audit WHERE action='upper_layering.generate'")) == 2
    assert len(x.sent) == 3


@pytest.mark.parametrize("action", ["ok", "unshare", "delete"])
def test_real_sdk_wait_revalidates_all_pages(materials, monkeypatch, action):
    x = materials
    sdk_only(monkeypatch)
    gate = sdk.GATE
    waiting = Event()
    wait = gate._cond.wait

    def observe(*args, **kwargs):
        waiting.set()
        return wait(*args, **kwargs)

    def accept(*args):
        x.sent.append(args[3])
        return (json.dumps(reply(x)), {"model": args[2]}), None

    monkeypatch.setattr(gate._cond, "wait", observe)
    monkeypatch.setattr(sdk, "_run_once", accept)
    with ThreadPoolExecutor(1) as pool:
        with gate.slot():
            answer = pool.submit(request, x, "auto")
            assert waiting.wait(10)
            assert gate.status()["active"] == gate.status()["waiting"] == 1
            change(x, action)
        status = answer.result(timeout=15)
    assert gate.status()["active"] == gate.status()["waiting"] == 0
    assert len(x.sent) == int(action == "ok")
    assert status in ((201,) if action == "ok" else (404, 409))
    assert not x.sent or MARK in x.sent[0]


@pytest.fixture
def chain(lab):
    x = lab
    core = "Oc1ccc([*:3][*:5][*:6])cc1"
    join = linked_r_chain(molecule(core))[0].join
    group = {
        "name": "G",
        "core": core,
        "assignments": {
            "private-A": [f"R3=O([*:3])[*:{join}]", f"R5=CCN[*:{join}]"],
            "private-B": [f"R3=O([*:3])[*:{join}]", f"R5=CCCN[*:{join}]"],
        },
    }
    x.head = x.save(b"id,SMILES\nprivate-A,Oc1ccc(ONCC)cc1\nprivate-B,Oc1ccc(ONCCC)cc1\n", group)
    x.url = x.root + "/revisions/" + x.head + "/linked-r-splits"
    return x


@pytest.mark.parametrize("action", ["ok", "delete", "member", "head", "batch"])
def test_manual_chain_rechecks_after_runner_initialization(chain, monkeypatch, action):
    x = chain
    sdk_only(monkeypatch)
    initialized = []

    class OfflineRunner(Runner):
        def __init__(self, *args):
            self.inbox = Queue()
            self.inbox.put({"stage": "ready"})
            self.ready = Event()

        def initialize(self, end):
            super().initialize(end)
            initialized.append(True)
            change(x, action)

        def _write(self, data):
            x.sent.append(json.loads(data)["prompt"])
            self.inbox.put({"turn": 1, "model": sdk.MODEL, "output": '{"classes":[]}'})

        def close(self):
            if getattr(self, "writer", None):
                self.writer.join(2)

    monkeypatch.setattr(sdk, "Runner", OfflineRunner)
    result = x.client.post(
        x.root + "/revisions/" + x.head + "/linked-r-splits",
        json={"group": "G", "ai_classify": True, "instruction": "R5 保留 N"},
    )
    assert initialized == [True]
    assert len(x.sent) == int(action == "ok")
    assert not x.sent or ("R5 保留 N" in x.sent[0] and "private-" not in x.sent[0])
    assert result.status_code in ((200,) if action == "ok" else (404, 409))
    assert len(x.query("SELECT id FROM revisions")) == 1


def during_first_document(monkeypatch, ready, operation):
    """Run a real change after authority lookup, while the evidence checks are still running."""
    from markush.claims import dispatch

    changed = []
    original = dispatch._document

    def read(*args, **kwargs):
        if ready and not changed:
            changed.append(True)
            operation()
        return original(*args, **kwargs)

    monkeypatch.setattr(dispatch, "_document", read)
    return changed


@pytest.mark.parametrize(
    "action,route",
    [
        (action, route)
        for action in ("ok", "unshare", "approval", "retry", "approval-during", "title")
        for route in ("job", "upper", "generate", "auto")
    ]
    + [(action, route) for action in ("manual-case", "manual-support") for route in ("generate", "auto")],
)
def test_deepseek_exact_material_and_retry(lab, monkeypatch, route, action):
    x = prepared_materials(lab, title_prefix="TITLE-ONLY-928-" if action == "title" else "")
    approval = {row["kind"]: row["sha256"] for row in x.query("SELECT kind,sha256 FROM documents")}
    batch = x.query("SELECT sha256 FROM batches")[0][0]
    path = x.store.root / "deepseek-layering.json"
    path.write_text(json.dumps({"batch_sha256": batch, "documents": approval}), encoding="utf8")
    if action.startswith("manual-"):
        add_manual(x, action.split("-")[1])
    opened = []
    if action == "approval-during":
        changed = during_first_document(monkeypatch, opened, lambda: path.write_text("{}", encoding="utf8"))

    class Offline:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            opened.append(True)
            if action == "approval":
                path.write_text("{}", encoding="utf8")
            if action == "unshare":
                change(x, action)
            return self

        def __exit__(self, *args):
            pass

        def post(self, url, *, json, timeout):
            x.sent.append(json["messages"][1]["content"])
            if action == "retry":
                change(x, "unshare")
            payload = (
                '{"suggestions":[]}' if route in ("job", "upper") else '{"layers":[],"expansion_gap":"test"}'
            )
            if action == "retry":
                payload = "{}"
            return httpx.Response(
                200,
                request=httpx.Request("POST", "https://test.invalid"),
                json={"choices": [{"finish_reason": "stop", "message": {"content": payload}}]},
            )

    monkeypatch.setattr(ds, "httpx", SimpleNamespace(Client=Offline, HTTPError=httpx.HTTPError))
    monkeypatch.setattr(ds, "deepseek_key", lambda: "synthetic")
    status = request(x, route)
    if action == "approval-during":
        assert changed
    if action.startswith("manual-"):
        assert not any("MANUAL-ONLY-977" in prompt for prompt in x.sent)
    else:
        assert opened
    if action == "title":
        titles = {row[0] for row in x.query("SELECT title FROM documents")}
        assert titles == {"TITLE-ONLY-928-case", "TITLE-ONLY-928-support"}
        assert len(x.sent) == 1 and "ONLYSUPPORT908" in x.sent[0]
        assert sorted(title for title in titles if title in x.sent[0]) == []
    success = action in ("ok", "title")
    assert len(x.sent) == int(success or action == "retry")
    assert not x.sent or MARK in x.sent[0]
    assert status in ((201, "done") if success else (404, 409, "failed"))
    assert len(x.query("SELECT id FROM opinions")) == int(success)


@pytest.mark.parametrize("action", ["ok", "unshare", "replace", "support"])
def test_job_cannot_substitute_other_material_while_queued(materials, monkeypatch, action):
    x = materials
    managed_client(x, monkeypatch, lambda: None)
    job = good(x.client.post(x.root + ROUTES["job"], json={"revision_id": x.head}))["job_id"]
    if action == "unshare":
        # A different usable reference is not an authorization for a new prompt.
        x.query("UPDATE documents SET kind='case' WHERE kind='support'")
    change(x, action)
    assert x.worker.once(assisted=True)
    assert len(x.sent) == int(action == "ok")
    assert x.query("SELECT status FROM jobs WHERE id=?", job)[0][0] == (
        "done" if action == "ok" else "failed"
    )


@pytest.mark.parametrize("action", ["ok", "withdraw", "edit"])
def test_shared_guidance_is_part_of_packet_authority(materials, monkeypatch, action):
    x = materials
    x.query("INSERT INTO packets VALUES('prior',?,'layering',?,'{}',1)", x.a, x.head)
    x.query(
        """INSERT INTO opinions(id,project_id,packet_id,revision_id,source,status,created,body,applied_revision)
               VALUES('accepted',?,'prior',?,'human','accepted',1,'{}',?)""",
        x.a,
        x.head,
        x.head,
    )
    x.query(
        "INSERT INTO case_guidance VALUES('guide',?,'accepted',?,?,'GUIDANCE998',1,0)",
        x.case,
        x.head,
        x.actor,
    )

    def mutate():
        if action == "withdraw":
            x.query("UPDATE case_guidance SET withdrawn=1")
        elif action == "edit":
            x.query("UPDATE case_guidance SET text='other'")

    managed_client(x, monkeypatch, mutate)
    status = request(x, "packet")
    assert len(x.sent) == int(action == "ok")
    assert not x.sent or "GUIDANCE998" in x.sent[0]
    assert status == (201 if action == "ok" else 409)


@pytest.mark.parametrize("action", ["ok", "environment", "retry"])
def test_sdk_subprocess_and_retry_boundaries(materials, monkeypatch, action):
    x = materials
    sdk_only(monkeypatch)
    monkeypatch.setattr(sdk, "_run_once", REAL_RUN_ONCE)

    @contextmanager
    def environment(_):
        if action == "environment":
            change(x, "unshare")
        yield {}

    def run(*args, **kwargs):
        payload = json.loads(kwargs["input"])
        x.sent.append(payload["prompt"])
        if action == "retry":
            change(x, "unshare")
            return SimpleNamespace(returncode=1)
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps({"model": payload["model"], "output": json.dumps(reply(x))}),
        )

    monkeypatch.setattr(sdk, "runner_environment", environment)
    monkeypatch.setattr(
        sdk,
        "subprocess",
        SimpleNamespace(run=run, TimeoutExpired=sdk.subprocess.TimeoutExpired),
    )
    status = request(x, "auto")
    assert len(x.sent) == int(action != "environment")
    assert all(MARK in text for text in x.sent)
    assert status in ((201,) if action == "ok" else (404, 409))
    assert sdk.GATE.status()["active"] == 0


@pytest.mark.parametrize("action", ["ok", "linked", "revoke-after-image", "replace-original", "provider"])
def test_upper_linked_pages_and_image_fallback(lab, monkeypatch, action):
    from markush.claims import upper_layering
    from markush.storage import add_evidence

    group = {
        "name": "G",
        "core": "c1ccccc1[*:3]",
        "assignments": {"1": ["CO[*:3]"], "2": ["N#CCO[*:3]"], "3": ["COC[*:3]"]},
    }
    lab.head = lab.save(b"id,SMILES\n1,COc1ccccc1\n2,N#CCOc1ccccc1\n3,COCc1ccccc1\n", group)
    x = attach_materials(lab)
    x.query(
        "UPDATE evidence SET label='权利要求 1',excerpt='Claim 1. R3 is selected from C1-C3 alkoxy, optionally substituted by cyano. ONLYSHARED903' WHERE id=?",
        x.case,
    )
    with x.store.connection(write=True) as db:
        linked = add_evidence(
            db,
            x.doc,
            1,
            "claim",
            "权利要求 2",
            "2. A compound of claim 1, wherein R3 is methoxy. LINKED902",
            text_source="pdf",
        )
    x.query(
        """UPDATE jobs SET result=json_set(result,'$.figure_pages',json_array(1))
               WHERE kind='pdf' AND target=?""",
        x.doc,
    )
    sdk_only(monkeypatch)
    rendered, deadlines = [], []

    def render(path, pages):
        rendered.append(pages)
        if action == "linked":
            x.query("UPDATE evidence SET superseded=1 WHERE id=?", linked)
        if action == "replace-original":
            x.store.original(x.doc).write_bytes(pdf("replacement"))
        return {1: "offline-image"}

    # This test exercises the real provider/model selection and image-to-text
    # retry policy. The separate SDK queue tests use the actual complete().
    def complete(prompt, **options):
        x.sent.append((prompt, options.get("images")))
        deadlines.append(options["deadline"])
        if action in ("revoke-after-image", "provider"):
            change(x, "unshare")
        if action == "provider":
            raise sdk.WorkBuddySDKError("synthetic failure")
        return '{"suggestions":[]}', {}

    monkeypatch.setattr(upper_layering, "render_pages", render)
    monkeypatch.setattr(sdk, "complete", complete)
    status = request(x, "upper")
    assert rendered == [[1]]
    assert (
        len(x.sent)
        == {
            "ok": 2,
            "linked": 0,
            "revoke-after-image": 1,
            "replace-original": 0,
            "provider": 1,
        }[action]
    )
    if x.sent:
        assert "LINKED902" in x.sent[0][0] and linked in x.sent[0][0] and MARK in x.sent[0][0]
        assert x.sent[0][1][0]["data"] == "offline-image"
        if action == "ok":
            assert not x.sent[1][1]
            assert deadlines[0] == deadlines[1]
    assert status in ((201,) if action == "ok" else (404, 409))


@pytest.mark.parametrize("action", ["ok", "second-turn", "writer", "during-write-check"])
def test_comparison_private_pipe_checks_each_turn(chain, monkeypatch, action):
    x = chain
    sdk_only(monkeypatch)

    from markush.api.formulas import linked
    from threading import current_thread

    original = linked.completed_coverage
    changed = []

    def during_read(*args):
        result = original(*args)
        if action == "during-write-check" and current_thread().name == "workbuddy-input" and not changed:
            change(x, "member")
            changed.append(True)
        return result

    monkeypatch.setattr(linked, "completed_coverage", during_read)

    class Offline(Runner):
        def __init__(self, *_):
            self.inbox = Queue()
            self.inbox.put({"stage": "ready"})
            self.ready = Event()

        def exchange(self, *args, **kwargs):
            if action == "writer":
                change(x, "member")
            return super().exchange(*args, **kwargs)

        def _write(self, data):
            x.sent.append(json.loads(data)["prompt"])
            if action == "second-turn":
                change(x, "member")
            output = '{"tool":"inspect","codes":["P1"]}' if len(x.sent) == 1 else '{"tool":"abstain"}'
            self.inbox.put({"turn": len(x.sent), "model": sdk.MODEL, "output": output})

        def close(self):
            if getattr(self, "writer", None):
                self.writer.join(2)

    monkeypatch.setattr(sdk, "Runner", Offline)
    result = x.client.post(
        x.url + "/compare",
        json={"group": "G", "use_model": True, "instruction": "保留两个碳"},
    )
    assert bool(changed) == (action == "during-write-check")
    assert len(x.sent) == {"ok": 2, "second-turn": 1, "writer": 0, "during-write-check": 0}[action]
    assert not any("private-" in text for text in x.sent)
    assert result.status_code == (200 if action == "ok" else 404)
    assert sdk.GATE.status()["active"] == 0


def test_local_only_has_no_material_delivery(materials):
    x = materials
    for route in ("upper", "auto", "packet", "job"):
        r = x.client.post(
            x.root + ROUTES[route],
            json={
                "revision_id": x.head,
                **({"task": "layering"} if route in ("auto", "packet") else {}),
            },
        )
        assert r.status_code == 409
    assert not x.query("SELECT id FROM packets")
    assert not x.query("SELECT id FROM opinions")


@pytest.mark.parametrize(
    "action",
    ["ok", "batch", "candidate", "existing-head", "first-head", "late-batch", "late-candidate", "late-head"],
)
def test_scaffold_packet_without_revision_uses_batch_and_candidate(lab, monkeypatch, action):
    x = lab
    data = b"id,SMILES\n1,Fc1nccc(C)c1\n2,Fc1nccc(CC)c1\n3,Clc1nccc(C)c1\n"
    imported = good(x.client.post(x.root + "/imports", files={"file": ("input.csv", data)}))
    job = imported["job_id"]
    assert x.worker.once()
    x.candidate = json.loads(x.query("SELECT result FROM jobs WHERE id=?", job)[0][0])["candidates"][0]["id"]

    def create_head():
        saved = good(
            x.client.post(
                x.root + "/revisions",
                json={
                    "stage": 1,
                    "batch_id": imported["batch_id"],
                    "title": "head",
                    "groups": [GROUP],
                    "write_combination_limits": True,
                },
            )
        )
        assert x.query("SELECT head_id FROM projects WHERE id=?", x.a)[0][0] == saved["revision_id"]

    if action == "existing-head":
        create_head()

    def mutate():
        if action == "first-head":
            create_head()
        elif action == "existing-head":
            return
        elif action == "candidate":
            x.query("UPDATE jobs SET result='{}' WHERE id=?", job)
        else:
            change(x, action)

    def received():
        if action == "late-head":
            change(x, "head")
        elif action == "late-batch":
            next_batch = good(
                x.client.post(
                    x.root + "/imports",
                    files={"file": ("next.csv", b"id,SMILES\n4,CC\n5,CCC\n")},
                )
            )
            assert next_batch["batch_id"] != imported["batch_id"]
            assert x.query("SELECT head_id FROM projects WHERE id=?", x.a)[0][0] is None
        elif action == "late-candidate":
            x.query("UPDATE jobs SET result='{}' WHERE id=?", job)

    if action == "late-head":
        create_head()
    managed_client(x, monkeypatch, lambda: None if action.startswith("late-") else mutate(), received)
    result = x.client.post(
        x.root + "/packets/auto",
        json={"task": "scaffold", "question": MARK, "revision_id": None},
    )
    success = action in ("ok", "existing-head")
    assert len(x.sent) == int(success or action.startswith("late-"))
    assert not x.sent or x.candidate in x.sent[0]
    assert result.status_code == (201 if success else 409)
    assert len(x.query("SELECT id FROM opinions")) == int(success)
    assert not x.query("SELECT id FROM opinions WHERE revision_id IS NOT NULL")


@pytest.mark.parametrize("action", ["ok", "source", "replace"])
def test_prior_art_packet_checks_selected_reference(materials, monkeypatch, action):
    x = materials
    x.prior = True
    x.query("UPDATE documents SET kind='prior',project_id=?,shared=0 WHERE id=?", x.a, x.doc)

    def mutate():
        if action == "source":
            x.query("UPDATE documents SET project_id=? WHERE id=?", x.b, x.doc)
        else:
            change(x, action)

    managed_client(x, monkeypatch, mutate)
    result = x.client.post(
        x.root + "/packets/auto",
        json={"task": "prior_art", "revision_id": x.head, "evidence_ids": [x.case]},
    )
    assert len(x.sent) == int(action == "ok")
    assert not x.sent or MARK in x.sent[0]
    assert result.status_code in ((201,) if action == "ok" else (404, 409))
    assert len(x.query("SELECT id FROM opinions")) == int(action == "ok")


def test_continuous_job_progress_blocks_unstable_handoff(materials, monkeypatch):
    from markush.claims.dispatch import Dispatch

    x = materials
    ready, writes = [], []
    managed_client(x, monkeypatch, lambda: ready.append(True))
    original = Dispatch._read

    def write_progress(self, db, *args):
        result = original(self, db, *args)
        if ready:
            x.query("UPDATE jobs SET progress=? WHERE kind='pdf' AND target=?", f"progress-{len(writes)}", x.doc)
            writes.append(True)
        return result

    with monkeypatch.context() as patch:
        patch.setattr(Dispatch, "_read", write_progress)
        assert request(x, "auto") == 409
    assert len(writes) == 3 and not x.sent and not x.query("SELECT id FROM opinions")
    assert request(x, "auto") == 201
    assert len(x.sent) == len(x.query("SELECT id FROM opinions")) == 1


@pytest.mark.parametrize("action", ["ok", "unrelated", "unshare", "setting-during"])
def test_revoke_inside_final_read(materials, monkeypatch, action):
    from markush.claims.dispatch import Dispatch

    x = materials
    ready, changed = [], []
    managed_client(x, monkeypatch, lambda: ready.append(True))
    original = Dispatch._read

    def checked(self, db, *args):
        result = original(self, db, *args)
        if ready and not changed:
            if action == "setting-during":
                monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "0")
            elif action == "unrelated":
                x.query("UPDATE projects SET name='other' WHERE id=?", x.b)
            else:
                change(x, action)
            changed.append(True)
        return result

    monkeypatch.setattr(Dispatch, "_read", checked)
    status = request(x, "auto")
    assert changed
    assert len(x.sent) == int(action in ("ok", "unrelated"))
    assert status == {"unshare": 404, "setting-during": 403}.get(action, 201)
    assert len(x.query("SELECT id FROM opinions")) == len(x.sent)


@pytest.mark.parametrize("action", ["ok", "other", "cancel", "member"])
def test_direct_split_during_last_check(lab, monkeypatch, action):
    from markush import linked_r_batch
    from markush.api.formulas import linked
    from markush.chemistry import decompose, identity

    x = lab
    smiles = "Cc1ncc(NC2CCN(S(=O)(=O)C)CC2)cc1"
    rows = [{"id": "A", "key": identity(molecule(smiles)), "problems": []}]
    group = decompose(rows, "Cc1ncc([*:3])cc1")["groups"][0]
    group.update(name="G", core="Cc1ncc([*:3][*:5])cc1")
    x.head = x.save(f"id,SMILES\nA,{smiles}\n".encode(), group)
    token = "a" * 32
    ready, checked = [], []
    original = linked.completed_coverage

    def during_read(*args):
        result = original(*args)
        if ready and not checked:
            checked.append(True)
            if action in ("cancel", "other"):
                target = token if action == "cancel" else "b" * 32
                assert good(x.client.post("/api/ai/previews/" + target + "/cancel"))["ok"]
            else:
                change(x, action)
        return result

    def post(url, *, json, **options):
        x.sent.append(json["messages"][1]["content"])
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"choices":{"F1":1}}'}}]})

    def client():
        ready.append(True)
        return SimpleNamespace(post=post, HTTPError=httpx.HTTPError)

    monkeypatch.setattr(sdk, "available", lambda: False)
    monkeypatch.setattr(linked_r_batch, "_direct_deepseek_key", lambda: "synthetic")
    monkeypatch.setattr(linked_r_batch, "_http_client", client)
    monkeypatch.setattr(linked, "completed_coverage", during_read)
    result = x.client.post(
        x.root + "/revisions/" + x.head + "/linked-r-splits",
        json={"group": "G", "ai_assign": True, "instruction": MARK},
        headers={"x-markush-preview": token},
    )
    assert checked
    assert len(x.sent) == int(action in ("ok", "other"))
    assert not x.sent or MARK in x.sent[0]
    assert result.status_code == {"ok": 200, "other": 200, "cancel": 409, "member": 404}[action]
    assert len(x.query("SELECT id FROM revisions")) == 1


@pytest.mark.parametrize(
    "action",
    [
        "ok",
        "add-image",
        "remove-image",
        "rules",
        "rules-loaded",
        "new-default",
        "rules-during",
        "image-during",
    ],
)
def test_upper_queue_binds_figures_and_rules(materials, monkeypatch, action):
    from markush.claims import upper_layering
    from markush.claims.generalization_rules import (
        default_rule_config,
        RULE_PUBLICATION,
        write_rule_state,
    )
    from markush.storage import audit

    x = materials
    sdk_only(monkeypatch)

    def figures(pages):
        x.query(
            """UPDATE jobs SET result=json_set(result,'$.figure_pages',json(?))
               WHERE kind='pdf' AND target=?""",
            json.dumps(pages),
            x.doc,
        )

    published = []

    def update_rules():
        rules = default_rule_config()
        for rule in rules["l3_rules"]:
            rule["name"] = "REVISED-" + rule["name"]
        with x.store.connection(write=True) as db:
            publication = audit(db, x.a, x.actor, RULE_PUBLICATION, "custom")
            write_rule_state(db, rules, publication)
        published.append(True)

    rendered = []
    if action.endswith("-during"):

        def mutate_file():
            if action == "image-during":
                x.store.original(x.doc).write_bytes(pdf("replacement"))
            else:
                update_rules()

        changed = during_first_document(monkeypatch, rendered, mutate_file)

    def render(path, pages):
        rendered.append(True)
        if action == "remove-image":
            figures([])
        if action == "rules-loaded":
            update_rules()
        return {1: "synthetic-image"}

    def complete(prompt, **options):
        x.sent.append(("REVISED-" in prompt, bool(options.get("images")), options["model"]))
        return '{"suggestions":[]}', {}

    monkeypatch.setattr(upper_layering, "render_pages", render)
    monkeypatch.setattr(sdk, "complete", complete)
    if action in ("ok", "remove-image", "rules-loaded", "rules-during", "image-during"):
        figures([1])
    job = good(x.client.post(x.root + ROUTES["job"], json={"revision_id": x.head}))["job_id"]
    if action == "add-image":
        figures([1])
    if action == "rules":
        update_rules()
    if action == "new-default":
        monkeypatch.setenv("MARKUSH_LAYERING_MODEL", "minimax-m3-pay")
    assert x.worker.once(assisted=True)
    if action.endswith("-during"):
        assert changed
    expected = {
        "ok": [(False, True, sdk.MODEL), (False, False, sdk.MODEL)],
        "new-default": [(False, False, sdk.MODEL)],
    }.get(action, [])
    if action.startswith("rules"):
        assert published
    assert x.sent == expected
    assert x.query("SELECT status FROM jobs WHERE id=?", job)[0][0] == ("done" if expected else "failed")
    assert len(x.query("SELECT id FROM opinions")) == int(bool(expected))


def add_manual(x, kind):
    project, doc = x.query("SELECT project_id,id FROM documents WHERE kind=?", kind)[0]
    ref = good(
        x.client.post(
            f"/api/projects/{project}/documents/{doc}/evidence",
            json={
                "page": 1,
                "section": "claim",
                "label": "manual",
                "excerpt": "MANUAL-ONLY-977",
            },
        )
    )
    setattr(x, kind, ref["id"])


def test_explicit_manual_page_keeps_managed_packet_available(materials, monkeypatch):
    x = materials
    add_manual(x, "case")
    managed_client(x, monkeypatch, lambda: None)
    assert request(x, "packet") == 201
    assert len(x.sent) == 1 and "MANUAL-ONLY-977" in x.sent[0]


@pytest.mark.parametrize("disable", [False, True])
def test_drawing_switch_during_writer_check(lab, monkeypatch, disable):
    from markush.api.formulas import drawing
    from markush.linked_r_batch import CHAIN_AI_SETTING
    from tests.support.stage1_drawing import CORE, sample

    x = lab
    imported = good(x.client.post(x.root + "/imports", files={"file": ("rows.csv", sample())}))
    assert x.worker.once()
    path = x.root + "/batches/" + imported["batch_id"] + "/drawing"
    job = good(x.client.post(path, json={"core": CORE, "expected_head": None}))["job_id"]
    assert x.worker.once()
    trial = json.loads(x.query("SELECT result FROM jobs WHERE id=?", job)[0][0])
    switch = x.store.root / CHAIN_AI_SETTING
    switch.touch()
    sdk_only(monkeypatch)
    ready, checked = [], []
    original = drawing.live_user

    def read(*args):
        actor = original(*args)
        if ready and not checked:
            checked.append(True)
            if disable:
                switch.rename(x.store.root / "disabled")
        return actor

    class Offline(Runner):
        def __init__(self, *_):
            self.inbox = Queue()
            self.inbox.put({"stage": "ready"})
            self.ready = Event()

        def exchange(self, *args, **kwargs):
            ready.append(True)
            return super().exchange(*args, **kwargs)

        def _write(self, data):
            x.sent.append(json.loads(data)["prompt"])
            self.inbox.put(
                {
                    "turn": len(x.sent),
                    "model": sdk.MODEL,
                    "output": '{"tool":"abstain"}',
                }
            )

        def close(self):
            if getattr(self, "writer", None):
                self.writer.join(3)

    monkeypatch.setattr(drawing, "live_user", read)
    monkeypatch.setattr(sdk, "Runner", Offline)
    response = x.client.post(
        path + "/compare",
        json={
            "expected_head": None,
            "job_id": job,
            "family": trial["families"][0]["key"],
            "interpret": True,
            "use_model": True,
            "instruction": "R17 取一个饱和碳，R26 只连接两段，剩余归 R32",
        },
    )
    assert checked
    assert len(x.sent) == int(not disable)
    assert response.status_code == (409 if disable else 200)
    assert not x.query("SELECT id FROM revisions")
    assert sdk.GATE.status()["active"] == 0


def test_managed_upper_keeps_explicit_titles(lab, monkeypatch):
    x = prepared_materials(lab, title_prefix="TITLE-ONLY-928-")
    managed_client(x, monkeypatch, lambda: None)
    assert request(x, "upper") == 201
    assert len(x.sent) == 1
    assert "TITLE-ONLY-928-case" in x.sent[0] and "TITLE-ONLY-928-support" in x.sent[0]


@pytest.fixture
def approval_lab(materials, monkeypatch):
    x = materials
    x.approval = x.store.root / "deepseek-layering.json"
    batch = x.query("SELECT sha256 FROM batches")[0][0]
    x.grants = {row["kind"]: row["sha256"] for row in x.query("SELECT kind,sha256 FROM documents")}

    def configure(**changes):
        raw = json.dumps({"batch_sha256": batch, "documents": {**x.grants, **changes}})
        x.approval.write_text(raw, encoding="utf8")

    x.configure = configure
    configure()
    x.withdraw = None

    class Offline:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            if x.withdraw == "before-send":
                configure(support=None)
            return self

        def __exit__(self, *args):
            pass

        def post(self, url, *, json, timeout):
            x.sent.append(json["messages"][1]["content"])
            if x.withdraw == "after-send":
                configure(support=None)
            result = '{"layers":[], "expansion_gap":"synthetic"}'
            return httpx.Response(
                200,
                request=httpx.Request("POST", "https://test.invalid"),
                json={"choices": [{"finish_reason": "stop", "message": {"content": result}}]},
            )

    monkeypatch.setattr(ds, "httpx", SimpleNamespace(Client=Offline, HTTPError=httpx.HTTPError))
    monkeypatch.setattr(ds, "deepseek_key", lambda: "synthetic")
    return x


def assert_approval_result(x, *, saved=False, delivered=False, support=False):
    assert len(x.sent) == int(delivered)
    if delivered:
        assert MARK in x.sent[0]
        assert ("ONLYSUPPORT908" in x.sent[0]) == support
    assert x.query("SELECT head_id FROM projects WHERE id=?", x.a)[0][0] == x.head
    packets = x.query("SELECT body FROM packets")
    opinions = x.query("SELECT id FROM opinions")
    audits = x.query("SELECT target FROM audit WHERE action IN ('upper_layering.generate','opinion.submit')")
    assert len(packets) == len(opinions) == len(audits) == int(saved)
    if saved:
        assert audits[0][0] == opinions[0][0]
        assert {r["id"] for r in json.loads(packets[0][0])["evidence"]} == (
            {x.case, x.support} if support else {x.case}
        )


@pytest.mark.parametrize("route", ["upper", "job"])
@pytest.mark.parametrize("value", [[], {}, None, float("nan")])
def test_approval_bad_case_is_a_controlled_conflict(approval_lab, route, value):
    x = approval_lab
    x.configure(case=value)
    response = x.client.post(x.root + ROUTES[route], json={"revision_id": x.head})
    assert response.status_code == 409
    assert not good(x.client.get(x.root))["deepseek_layering"]
    assert not x.query("SELECT id FROM jobs WHERE kind='upper_layering'")
    assert_approval_result(x)


@pytest.mark.parametrize("route", ["upper", "job"])
@pytest.mark.parametrize("value", [float("nan"), ["invalid"], {"bad": True}, None, "0" * 64, "valid"])
def test_approval_auto_selects_only_granted_pages(approval_lab, route, value):
    x = approval_lab
    if value != "valid":
        x.configure(support=value)
    assert good(x.client.get(x.root))["deepseek_layering"]
    assert request(x, route) == ("done" if route == "job" else 201)
    assert_approval_result(x, saved=True, delivered=True, support=value == "valid")


@pytest.mark.parametrize("route", ["upper", "job"])
@pytest.mark.parametrize("phase", ["before-send", "after-send"])
def test_approval_support_revoked_after_selection(approval_lab, route, phase):
    x = approval_lab
    x.withdraw = phase
    assert request(x, route) == ("failed" if route == "job" else 409)
    assert_approval_result(x, delivered=phase == "after-send", support=True)


@pytest.mark.parametrize("route", ["upper", "job"])
@pytest.mark.parametrize("initial", ["missing", "case-only"])
def test_approval_never_combines_different_reads(approval_lab, monkeypatch, initial, route):
    from pathlib import Path

    from markush.claims import upper_service

    x = approval_lab
    body = {"revision_id": x.head}
    if route == "job":
        job = good(x.client.post(x.root + ROUTES[route], json=body))["job_id"]
    if initial == "missing":
        x.approval.unlink()
    else:
        x.configure(support=None)

    changed = []
    original_read = Path.read_text

    def replace_after_read(path, *args, **kwargs):
        try:
            return original_read(path, *args, **kwargs)
        finally:
            if path == x.approval and not changed:
                x.configure()
                changed.append(True)

    selected = []
    original_select = upper_service.upper_case_ids

    def select(*args, **kwargs):
        selected.append(args[2])
        return original_select(*args, **kwargs)

    monkeypatch.setattr(Path, "read_text", replace_after_read)
    monkeypatch.setattr(upper_service, "upper_case_ids", select)
    if route == "job":
        assert x.worker.once(assisted=True)
        assert x.query("SELECT status FROM jobs WHERE id=?", job)[0][0] == "failed"
    else:
        assert x.client.post(x.root + ROUTES[route], json=body).status_code == 409
    assert changed
    assert not selected
    assert_approval_result(x)


@pytest.mark.parametrize("route", ["auto", "generate"])
def test_approval_explicit_unapproved_support_rejects_entire_request(approval_lab, route):
    x = approval_lab
    x.configure(support=float("nan"))
    assert request(x, route) == 409
    assert_approval_result(x)


@pytest.mark.parametrize("route", ["auto", "generate"])
def test_approval_automatic_case_survives_invalid_support(approval_lab, route):
    x = approval_lab
    x.configure(support=float("nan"))
    response = x.client.post(x.root + ROUTES[route], json={"task": "layering", "revision_id": x.head})
    assert response.status_code == 201
    assert_approval_result(x, saved=True, delivered=True)


def test_approval_later_grant_cannot_expand_explicit_selection(approval_lab, monkeypatch):
    from markush.claims import layer_review

    x = approval_lab
    x.configure(support=None)
    original = layer_review.approved_documents
    changed = []

    def approve_later(*args):
        documents = original(*args)
        if not changed:
            x.configure()
            changed.append(True)
        return documents

    monkeypatch.setattr(layer_review, "approved_documents", approve_later)
    assert request(x, "generate") == 409
    assert changed
    assert_approval_result(x)


@pytest.mark.parametrize("change", ["bad-case", "lost-support", "other-case"])
def test_approval_changes_while_queued_invalidate_bound_material(approval_lab, change):
    x = approval_lab
    response = x.client.post(x.root + ROUTES["job"], json={"revision_id": x.head})
    assert response.status_code == 202
    job = good(response)["job_id"]
    if change == "lost-support":
        x.configure(support=[])
    else:
        x.configure(case={} if change == "bad-case" else "0" * 64)
    assert x.worker.once(assisted=True)
    assert x.query("SELECT status FROM jobs WHERE id=?", job)[0][0] == "failed"
    assert_approval_result(x)


@pytest.mark.parametrize("route", ["upper", "job"])
def test_approval_checks_scope_between_separate_reads(approval_lab, monkeypatch, route):
    from markush.claims import layer_review

    x = approval_lab
    original = layer_review.approved_documents
    changed = []

    def narrow_after_snapshot(*args):
        documents = original(*args)
        if not changed:
            x.configure(support=None)
            changed.append(True)
        return documents

    monkeypatch.setattr(layer_review, "approved_documents", narrow_after_snapshot)
    response = x.client.post(x.root + ROUTES[route], json={"revision_id": x.head})
    assert changed
    assert response.status_code == 409
    assert "分层模型" in response.json()["detail"]
    assert_approval_result(x)


@pytest.mark.parametrize("support", [True, False])
def test_approval_ordinary_auto_preserves_granted_pages(approval_lab, support):
    x = approval_lab
    if not support:
        x.configure(support=None)
    response = x.client.post(x.root + ROUTES["auto"], json={"task": "layering", "revision_id": x.head})
    assert response.status_code == 201
    assert_approval_result(x, saved=True, delivered=True, support=support)


@pytest.mark.parametrize("route,status", [("auto", 409), ("generate", 400)])
def test_approval_no_matching_case_preserves_route_error(approval_lab, route, status):
    x = approval_lab
    x.configure(case="0" * 64)
    response = x.client.post(x.root + ROUTES[route], json={"task": "layering", "revision_id": x.head})
    assert response.status_code == status
    assert_approval_result(x)


@pytest.mark.parametrize("route", ["auto", "upper", "job"])
def test_approval_excludes_other_visible_case(approval_lab, route):
    x = approval_lab
    extra = good(
        x.client.post(
            x.root + "/documents",
            data={"kind": "case", "title": "other"},
            files={"file": ("other.pdf", pdf("Claim 1. R1 is alkoxy. OTHERCASE935"), "application/pdf")},
        )
    )["document_id"]
    assert x.worker.once()
    evidence = good(x.client.get(x.root + "/documents/" + extra + "/evidence"))
    assert any("OTHERCASE935" in row["excerpt"] for row in evidence)
    if route == "auto":
        result = x.client.post(x.root + ROUTES[route], json={"task": "layering", "revision_id": x.head})
        assert result.status_code == 201
    else:
        assert request(x, route) == ("done" if route == "job" else 201)
    assert_approval_result(x, saved=True, delivered=True, support=True)
    assert "OTHERCASE935" not in x.sent[0]


def test_approval_restore_requires_new_job_and_current_file(approval_lab, tmp_path):
    from markush.infrastructure.backup import backup, restore

    x = approval_lab
    body = {"revision_id": x.head}
    job = good(x.client.post(x.root + ROUTES["job"], json=body))["job_id"]
    archive = backup(x.store, tmp_path / "snapshot.zip")
    restored = restore(tmp_path / "restored", archive)
    path = restored / x.approval.name
    assert not path.exists()
    app = create_app(restored, run_worker=False)
    with TestClient(app, headers=HEADERS) as client:
        store = app.state.store
        with store.connection() as db:
            task = db.execute("SELECT status,payload FROM jobs WHERE id=?", (job,)).fetchone()
            assert task["status"] == "failed"
            assert not {"actor", "allow_external"}.intersection(json.loads(task["payload"]))
            assert not db.execute("SELECT 1 FROM sessions").fetchone()
        login(client, "operator")
        assert client.post(x.root + ROUTES["upper"], json=body).status_code == 409
        path.write_bytes(x.approval.read_bytes())
        assert not app.state.worker.once(assisted=True)
        assert not x.sent
        assert client.post(x.root + ROUTES["upper"], json=body).status_code == 201
        assert len(x.sent) == 1 and MARK in x.sent[0] and "ONLYSUPPORT908" in x.sent[0]
        with store.connection() as db:
            assert db.execute("SELECT count(*) FROM opinions").fetchone()[0] == 1
            assert (
                db.execute("SELECT count(*) FROM audit WHERE action='upper_layering.generate'").fetchone()[0]
                == 1
            )


@pytest.mark.parametrize("action", ["ok", "candidate", "batch", "head"])
def test_manual_scaffold_feedback_is_bound_to_snapshot(lab, action):
    x = lab
    data = b"id,SMILES\n1,Fc1nccc(C)c1\n2,Fc1nccc(CC)c1\n3,Clc1nccc(C)c1\n"
    imported = good(x.client.post(x.root + "/imports", files={"file": ("input.csv", data)}))
    job = imported["job_id"]
    assert x.worker.once()
    candidate = json.loads(x.query("SELECT result FROM jobs WHERE id=?", job)[0][0])["candidates"][0]["id"]
    packet = good(x.client.post(x.root + "/packets", json={"task": "scaffold", "revision_id": None}))
    if action == "batch":
        next_batch = good(
            x.client.post(x.root + "/imports", files={"file": ("next.csv", b"id,SMILES\n4,CC\n5,CCC\n")})
        )
        assert next_batch["batch_id"] != imported["batch_id"]
    elif action == "candidate":
        x.query("UPDATE jobs SET result='{}' WHERE id=?", job)
    elif action == "head":
        good(
            x.client.post(
                x.root + "/revisions",
                json={
                    "stage": 1,
                    "batch_id": imported["batch_id"],
                    "title": "head",
                    "groups": [GROUP],
                    "write_combination_limits": True,
                },
            )
        )
    before = x.query("SELECT count(*) FROM opinions")[0][0]
    audit_count = x.query("SELECT count(*) FROM audit")[0][0]
    suggestion = dict(severity="warning", text="合成核对建议", candidate_id=candidate, evidence_ids=[])
    response = x.client.post(
        x.root + "/opinions",
        json=dict(packet_id=packet["packet_id"], source="workbuddy", suggestions=[suggestion]),
    )
    assert response.status_code == (201 if action == "ok" else 409), response.text
    assert x.query("SELECT count(*) FROM opinions")[0][0] == before + int(action == "ok")

    if action != "ok":
        assert x.query("SELECT count(*) FROM audit")[0][0] == audit_count


@pytest.mark.parametrize("switch", [False, True])
def test_program_layering_reply_is_bound_to_requested_revision(materials, monkeypatch, switch):
    x = materials
    heads = [x.head]

    def received():
        if switch:
            saved = good(x.client.post(x.root + "/revisions/" + x.head + "/editable-copy"))
            heads.append(saved["revision_id"])

    response = reply(x)
    del response["suggestions"][0]["layering"]
    managed_client(x, monkeypatch, lambda: None, received, response=response)
    assert request(x, "auto") == (409 if switch else 201)
    assert len(x.sent) == 1
    assert x.query("SELECT head_id FROM projects WHERE id=?", x.a)[0][0] == heads[-1]
    assert [tuple(row) for row in x.query("SELECT revision_id,source FROM opinions")] == (
        [] if switch else [(x.head, "program")]
    )
    assert len(x.query("SELECT id FROM packets")) == 1


@pytest.mark.parametrize("valid", [False, True])
def test_guidance_without_choices_only_for_upper(materials, monkeypatch, valid):
    x = materials
    guidance = {"style_notes": [{"case_ids": [x.case if valid else "unavailable"], "note": "合成写作指引"}]}
    response = {"suggestions": [], "patent_guidance": guidance}
    managed_client(x, monkeypatch, lambda: None, response=response)
    assert request(x, "auto") == 502
    assert not x.query("SELECT id FROM opinions")
    assert request(x, "upper") == 201
    assert len(x.sent) == 2
    (row,) = x.query("SELECT source,body FROM opinions")
    draft = json.loads(row["body"])["upper_draft"]
    assert draft["patent_guidance"]["style_notes"] == (guidance["style_notes"] if valid else [])
    assert row["source"] == ("workbuddy_api" if valid else "program")


@pytest.mark.parametrize("candidates,valid", [(True, True), (True, False), (False, True), (False, False)])
def test_upper_guidance_provenance_in_summary_and_word(lab, monkeypatch, candidates, valid):
    from io import BytesIO
    from docx import Document

    x = lab
    if candidates:
        x.head = x.save(
            b"id,SMILES\n1,COc1ccccc1\n2,N#CCOc1ccccc1\n3,COCc1ccccc1\n",
            dict(name="式 I", core="c1ccccc1[*:3]",
                 assignments={"1": ["CO[*:3]"], "2": ["N#CCO[*:3]"], "3": ["COC[*:3]"]}),
        )
        attach_materials(x)
    else:
        prepared_materials(x)
    note = {"case_ids": [x.case if valid else "unknown"], "note": "模型提供的合法合成指引"}
    response = {"suggestions": [], "patent_guidance": {"style_notes": [note]}}
    managed_client(x, monkeypatch, lambda: None, response=response)
    receipt = good(x.client.post(x.root + ROUTES["upper"], json={"revision_id": x.head}))
    assert len(x.sent) == 1
    url = x.root + "/layering/upper/" + receipt["ids"][0]
    upper = good(x.client.get(url))["upper"]
    row, = good(x.client.get(x.root))["opinions"]
    assert bool(upper["definitions"]) == candidates
    assert upper["patent_guidance"]["style_notes"] == ([note] if valid else [])
    assert upper["source"] == row["source"] == ("workbuddy_api" if valid else "program")
    if candidates and valid:
        assert upper["definitions_source"] == "program"
        assert "程序" in row["body"]["text"] and "写作指引" in row["body"]["text"]
        assert "程序" in upper["notice"] and "写作指引" in upper["notice"]
    for edit in (False, True):
        result = x.client.get(url + "/word", params={"opinion_token": upper["opinion_token"], "chemdraw": edit})
        assert result.status_code == 200
        text = "\n".join(p.text for p in Document(BytesIO(result.content)).paragraphs)
        assert ("WorkBuddy 企业 Agent" in text) == valid
        assert (note["note"] in text) == valid
        if candidates and valid:
            assert "写作指引由 WorkBuddy 企业 Agent 提供。" in text
            assert "上位候选由程序" in text and "未形成可引用的模型归纳" not in text
    assert receipt["opinion_token"] == upper["opinion_token"] == row["opinion_token"]
