"""Check current API contracts, stable hooks, and bounded reuse under contention."""
from types import ModuleType
from unittest.mock import patch

from markush.substituents.review import fragments
from tests.support.fragment_networks import dataset
from tests.support import workspace_v2
from tests.support.review_examples import series

lab = workspace_v2.lab


def test_projection_lru_rotates_formulas_but_never_shares_review_objects():
    cache = fragments.SavedProjection()
    scope = ("user", "workspace", "revision")
    with patch.object(fragments, "saved_index", side_effect=lambda f, rows: {"tag": f["tag"]}) as make:
        for name in "ABABA":
            data = cache.read(scope, {"tag": name}, [])
            assert data["tag"] == name
            data.clear()
        assert make.call_count == 2
        for i in range(20):
            cache.read(scope, {"tag": str(i)}, [])
        cache.read(scope, {"tag": "B"}, [])
        assert make.call_count == 23
        cache.read(("other", *scope[1:]), {"tag": "B"}, [])
        assert make.call_count == 24


def test_worker_prepares_fragment_book_before_publishing_and_http_rechecks(lab, monkeypatch):
    from markush.substituents.fragments import choices
    from tests.support.workspace_v2 import post, upload, wait
    from tests.support.review_examples import table
    import threading

    client, root, _ = lab
    core, samples = series("400")
    batch = upload(client, root, table(samples[:80])).json()["batch_id"]
    path = root + "/batches/" + batch + "/drawing"
    calls = []
    original = choices.build_book

    def counted(*args, **kw):
        calls.append(threading.current_thread().name)
        return original(*args, **kw)

    monkeypatch.setattr(choices, "build_book", counted)
    job = post(client, path, json=dict(core=core, expected_head=None))["job_id"]
    public = wait(client, root+"/jobs/"+job)
    assert "_fragment_book" not in public and "_fragment_index" not in public
    assert len(calls) == 1 and calls[0].startswith("markush-worker-")
    body = dict(job_id=job, expected_head=None)
    first = post(client, path+"/fragment-choices", json=body)
    assert first["fragments"] and first == post(client, path+"/fragment-choices", json=body)
    assert len(calls) == 1
    assert client.post(path+"/fragment-choices", json=dict(body, expected_head="old")).status_code == 409


def test_catalog_capabilities_do_not_depend_on_version_suffix():
    from markush.substituents.drawing import catalog
    data = dataset(*series("complex"))
    data["version"] = "opaque"
    from markush.substituents.drawing.batch import BatchCuts
    with patch("markush.substituents.drawing.batch.BatchCuts", wraps=BatchCuts) as batch:
        catalog.catalog(data)
        assert batch.call_count == 1
        batch.reset_mock()
        catalog.catalog(dict(dataset("CC[*:1]", ["CCN"]), version="junk.pair2"))
        assert not batch.called


def test_compatibility_does_not_rebind_module_types_or_forge_class_owners():
    from markush import export
    from markush.exports import drafts
    from markush.api import design_comparison
    from markush.substituents.review import assignments, cut_preview, handlers
    assert type(drafts) is ModuleType and type(export) is ModuleType
    for module, model in [(assignments, assignments.Target), (cut_preview, cut_preview.Target),
                          (handlers, handlers.Selection), (design_comparison, design_comparison.Selection)]:
        assert model.__module__ == module.__name__


def test_only_deliberate_client_errors_are_returned_verbatim(lab):
    from markush.errors import InvalidInput

    client = lab[0]

    @client.app.get("/api/test/invariant")
    def internal():
        raise ValueError("private server path")

    @client.app.get("/api/test/validation")
    def user_input():
        raise InvalidInput("please choose a row")

    response = client.get("/api/test/invariant")
    assert response.status_code == 500 and "private" not in response.text
    response = client.get("/api/test/validation")
    assert response.status_code == 400 and response.json()["detail"] == "please choose a row"


def test_old_proofs_reused_only_on_clean_reads_until_next_commit(tmp_path, monkeypatch):
    from markush.storage import Store
    from markush.substituents.drawing import catalog

    store = Store(tmp_path)
    with store.connection() as writer:
        writer.executescript("""
            CREATE TABLE stage1_drawing_history(revision_id TEXT, decisions TEXT);
            INSERT INTO stage1_drawing_history VALUES ('rev', '{"k":{"chosen":["abc"]}}');
            CREATE TABLE source (n INTEGER);
            INSERT INTO source VALUES (0);
        """)
    reads = []

    def prove(db, revision, history, inherited):
        reads.append(revision)
        history["k"]["value"] = db.execute("select n from source").fetchone()[0]

    monkeypatch.setattr(catalog, "mark_review_origins", prove)
    with store.connection() as reader:
        catalog.history_for(reader, "rev")["k"].clear()
        assert catalog.history_for(reader, "rev")["k"]["value"] == 0
        assert reads == ["rev"]
        with store.connection() as writer:
            writer.executescript("update source set n=1")
        assert catalog.history_for(reader, "rev")["k"]["value"] == 1
        reader.execute("update source set n=2")
        assert catalog.history_for(reader, "rev")["k"]["value"] == 2
        reader.rollback()
        assert catalog.history_for(reader, "rev")["k"]["value"] == 1


def test_projection_budget_and_lru_recency():
    from markush.infrastructure.projections import ProjectionCache

    cache = ProjectionCache(entries=5, capacity=8, per_item=4)
    made = []
    for key in ("aa", "bb", "aa", "cc", "aa", "bb", "oversize", "oversize"):
        def produce():
            made.append(key)
            return key
        assert cache.read("scope", key, produce) == key
    assert made == ["aa", "bb", "cc", "bb", "oversize", "oversize"]


def test_cold_misses_share_one_projection_and_never_share_returned_objects():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from time import sleep

    from markush.infrastructure.projections import ProjectionCache
    cache = ProjectionCache()
    calls = []
    start = Barrier(4)

    def produce():
        calls.append(1)
        sleep(0.05)
        return {"rows": [1, 2]}

    def read(_):
        start.wait(timeout=5)
        return cache.read("project", "drawing", produce)

    with ThreadPoolExecutor(4) as threads:
        results = list(threads.map(read, range(4)))
    results[0]["rows"].clear()
    assert len(calls) == 1 and all(r == {"rows": [1, 2]} for r in results[1:])


def test_released_waiters_can_retry_failed_producers():
    from markush.infrastructure.projections import ProjectionCache
    import pytest

    cache = ProjectionCache()

    def reject():
        raise ValueError("broken projection")

    with pytest.raises(ValueError):
        cache.read("scope", "entry", reject)
    assert cache.read("scope", "entry", lambda: 2) == 2
