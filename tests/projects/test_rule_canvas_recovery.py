"""Rule publication and private canvas recovery using synthetic local data."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import copy
import json
import sqlite3
from uuid import uuid4
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from rdkit import Chem

from markush.app import create_app
from markush.claims.fragment_classification import classify_fragment
from markush.claims.generalization_rules import _compile_rule_set, load_rule_config
from markush.infrastructure.backup import backup, restore
from markush.projects import navigation
from markush.storage import Store
from tests.support.workspace_v2 import HEADERS, post, upload


def local_client(root, tmp_path):
    return TestClient(
        create_app(root, static_dir=tmp_path / "static", run_worker=False, local_preview=True),
        headers=HEADERS,
        base_url="http://127.0.0.1",
        client=("127.0.0.1", 50000),
    )


def rule_url(client):
    project = post(client, "/api/projects", json={"name": "Synthetic recovery"})["id"]
    return f"/api/projects/{project}/layering/rules"


def custom_rules(current):
    config = copy.deepcopy(current["rules"])
    config["custom_rules"] = [{"id": "silicon", "name": "silyl", "smarts": "[#14]"}]
    return {"rules": config, "rules_token": current["rules_token"]}


def classification(config):
    result = classify_fragment("[*:1][SiH3]", rule_set=_compile_rule_set(config))
    return result["covered"], result.get("l3")


def publications(store):
    with store.connection() as db:
        return [
            row[0]
            for row in db.execute(
                "SELECT target FROM audit WHERE action='generalization.rules.update' ORDER BY id"
            )
        ]


def test_rule_publication_and_audit_roll_back_on_failed_commit(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "admin")
    root = tmp_path / "source"
    with local_client(root, tmp_path) as client:
        path = rule_url(client)
        original = client.get(path).json()
        body = custom_rules(original)
        store = client.app.state.store
        # The audit INSERT succeeds. The deferred constraint fails at COMMIT.
        with store.connection(write=True) as db:
            db.execute("CREATE TABLE parent_fixtures(id INTEGER PRIMARY KEY)")
            db.execute("""CREATE TABLE failed_publications(
                id INTEGER REFERENCES parent_fixtures(id) DEFERRABLE INITIALLY DEFERRED)""")
            db.execute("""CREATE TRIGGER inject_commit_failure AFTER INSERT ON audit
                WHEN NEW.action='generalization.rules.update'
                BEGIN INSERT INTO failed_publications VALUES (1); END""")
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            client.put(path, json=body)
        assert publications(store) == []
        with store.connection(write=True) as db:
            db.execute("DROP TRIGGER inject_commit_failure")

    with local_client(root, tmp_path) as restarted:
        assert restarted.get(path).json() == original
        assert classification(restarted.get(path).json()["rules"]) == (False, None)
        assert restarted.put(path, json=body).is_success
        assert classification(restarted.get(path).json()["rules"]) == (True, "silicon")
        assert restarted.put(path, json={**body, "reset": True}).status_code == 409
        assert publications(restarted.app.state.store) == ["custom"]


@pytest.mark.parametrize("stop", ["audit", "generalization_rule_state"])
def test_rule_statement_failure_leaves_no_partial_publication(tmp_path, monkeypatch, stop):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "admin")
    with local_client(tmp_path / "source", tmp_path) as client:
        path = rule_url(client)
        original = client.get(path).json()
        store = client.app.state.store
        with store.connection(write=True) as db:
            db.execute(f"""CREATE TRIGGER stop_publication BEFORE INSERT ON {stop}
                BEGIN SELECT RAISE(ABORT, 'synthetic write failure'); END""")
        with pytest.raises(sqlite3.IntegrityError, match="synthetic write failure"):
            client.put(path, json=custom_rules(original))
        assert client.get(path).json() == original
        assert publications(store) == []


def test_two_admins_cannot_replace_each_others_publication_with_a_stale_token(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "admin")
    app = create_app(tmp_path / "source", static_dir=tmp_path / "static", run_worker=False)
    # Start the app only once. Both requests use distinct authenticated sessions.
    with TestClient(app, headers=HEADERS) as first, closing(TestClient(app, headers=HEADERS)) as second:
        key = "synthetic-rule-test"
        store = first.app.state.store
        for client, name in ((first, "one"), (second, "two")):
            store.add_user(name, key, admin=True)
            post(client, "/api/login", json={"username": name, "password": key})
        path = rule_url(first)
        body_one = custom_rules(first.get(path).json())
        body_two = custom_rules(second.get(path).json())
        body_two["rules"]["custom_rules"][0]["name"] = "alternate silyl"
        with ThreadPoolExecutor(max_workers=2) as requests:
            pending = [
                requests.submit(client.put, path, json=body)
                for client, body in (
                    (first, body_one),
                    (second, body_two),
                )
            ]
            responses = [operation.result() for operation in pending]
        assert sorted(response.status_code for response in responses) == [200, 409]
        succeeded = next(response.json() for response in responses if response.is_success)
        current = first.get(path).json()
        assert current["rules"] == succeeded["rules"] and current["rules_token"] == succeeded["rules_token"]
        assert publications(store) == ["custom"]


@pytest.mark.parametrize("version", ["built-in", "custom", "reset"])
def test_backup_restores_the_same_published_rule_version(tmp_path, monkeypatch, version):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "admin")
    with local_client(tmp_path / "source", tmp_path) as client:
        path = rule_url(client)
        if version != "built-in":
            current = client.get(path).json()
            assert client.put(path, json=custom_rules(current)).is_success
        if version == "reset":
            token = client.get(path).json()["rules_token"]
            assert client.put(path, json={"reset": True, "rules_token": token}).is_success
        before = client.get(path).json()
        expected_classification = (True, "silicon") if version == "custom" else (False, None)
        assert classification(before["rules"]) == expected_classification
        audited = publications(client.app.state.store)
        archive = backup(client.app.state.store, tmp_path / "snapshot.zip")
    root = restore(tmp_path / "restored", archive)
    with local_client(root, tmp_path) as recovered:
        after = recovered.get(path).json()
        assert after == before
        assert classification(after["rules"]) == expected_classification
        assert publications(recovered.app.state.store) == audited


def test_backup_reads_the_committed_state_while_a_publication_is_pending(tmp_path, monkeypatch):
    from markush.claims import layering

    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "admin")
    archive = tmp_path / "snapshot.zip"
    write = layering.write_rule_state

    with local_client(tmp_path / "source", tmp_path) as client:
        path = rule_url(client)
        original = client.get(path).json()
        store = client.app.state.store

        def snapshot_before_commit(db, config, publication):
            token = write(db, config, publication)
            backup(store, archive)
            return token

        monkeypatch.setattr(layering, "write_rule_state", snapshot_before_commit)
        assert client.put(path, json=custom_rules(original)).is_success
        assert publications(store) == ["custom"]
    restored = restore(tmp_path / "restored", archive)
    with local_client(restored, tmp_path) as recovered:
        assert recovered.get(path).json() == original
        assert publications(recovered.app.state.store) == []


def zip_database(database, archive):
    with ZipFile(archive, "w") as bundle:
        bundle.write(database, "lab.sqlite3")
    return archive


@pytest.mark.parametrize(
    ("damage", "message"),
    [
        ("DELETE FROM generalization_rule_state", "缺少生效概括规则"),
        ("DROP TABLE generalization_rule_state", "无法读取数据库中的生效概括规则"),
        ("UPDATE generalization_rule_state SET config='{}'", "概括规则摘要不匹配"),
        ("DELETE FROM audit WHERE action='generalization.rules.update'", "缺少对应发布审计"),
        ("UPDATE generalization_rule_state SET publication_id=NULL", "审计关联与生效版本不一致"),
        (
            "UPDATE generalization_rule_state SET publication_id="
            "(SELECT min(id) FROM audit WHERE action='generalization.rules.update')",
            "审计关联与生效版本不一致",
        ),
    ],
)
def test_backup_and_restore_reject_missing_or_damaged_rule_state(tmp_path, monkeypatch, damage, message):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "admin")
    with local_client(tmp_path / "source", tmp_path) as client:
        path = rule_url(client)
        assert client.put(path, json=custom_rules(client.get(path).json())).is_success
        token = client.get(path).json()["rules_token"]
        assert client.put(path, json={"reset": True, "rules_token": token}).is_success
        store = client.app.state.store
    with closing(sqlite3.connect(store.database)) as db, db:
        db.execute(damage)
    unpublished = tmp_path / "unpublished.zip"
    with pytest.raises(ValueError, match=message):
        backup(store, unpublished)
    assert not unpublished.exists()
    damaged = zip_database(store.database, tmp_path / "damaged.zip")
    destination = tmp_path / "restored"
    with pytest.raises(ValueError, match=message):
        restore(destination, damaged)
    assert not destination.exists()


def make_legacy_database(root):
    store = Store(root)
    store.initialize()
    with store.connection(write=True) as db:
        db.execute("DROP TABLE generalization_rule_state")
        db.execute("DROP INDEX generalization_rule_audit")
        db.execute("PRAGMA user_version=0")
    return store


def test_legacy_rule_file_migrates_once_and_is_included_in_managed_backup(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "admin")
    store = make_legacy_database(tmp_path / "legacy")
    with store.connection(write=True) as db:
        db.execute(
            "INSERT INTO audit(action,target,created) VALUES('generalization.rules.update','custom',1)"
        )
    archive = zip_database(store.database, tmp_path / "legacy.zip")
    rejected = tmp_path / "missing"
    with pytest.raises(ValueError, match="缺少配套概括规则文件"):
        restore(rejected, archive)
    assert not rejected.exists()
    with pytest.raises(ValueError, match="缺少配套概括规则文件"):
        store.initialize()
    override = store.root / "generalization-rules.json"
    override.write_text("{", encoding="utf-8")
    with pytest.raises(ValueError, match="旧版概括规则文件损坏"):
        store.initialize()
    config = custom_rules({"rules": load_rule_config(), "rules_token": None})["rules"]
    override.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="先停写"):
        backup(store, tmp_path / "unmanaged.zip")
    with local_client(store.root, tmp_path) as client:
        path = rule_url(client)
        original = client.get(path).json()
        assert original["rules"] == config
        assert publications(store) == ["custom"]
        with store.connection() as db:
            migration = db.execute(
                "SELECT target FROM audit WHERE action='generalization.rules.migrate'"
            ).fetchall()
            assert [row[0] for row in migration] == [original["rules_token"]]
    override.write_text("{", encoding="utf-8")
    assert load_rule_config(store.root) == config
    archive = backup(store, tmp_path / "managed.zip")
    restored = restore(tmp_path / "recovered", archive)
    with local_client(restored, tmp_path) as client:
        assert client.get(path).json() == original
        assert classification(original["rules"]) == (True, "silicon")
    assert not (restored / override.name).exists()


def test_old_archive_without_publications_remains_recoverable(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "admin")
    store = make_legacy_database(tmp_path / "legacy")
    archive = zip_database(store.database, tmp_path / "legacy.zip")
    root = restore(tmp_path / "restored", archive)
    with local_client(root, tmp_path) as client:
        data = client.get(rule_url(client)).json()
        assert data["rules"] == data["default_rules"]
        assert publications(client.app.state.store) == []


def test_same_second_canvas_update_survives_rotation_and_restart(tmp_path, monkeypatch):
    root = tmp_path / "source"
    monkeypatch.setattr(navigation, "now", lambda: 1_800_000_000)
    with local_client(root, tmp_path) as client:
        project = post(client, "/api/projects", json={"name": "Synthetic canvases"})["id"]
        project_url = f"/api/projects/{project}"
        imported = upload(client, project_url)
        assert imported.is_success, imported.text
        batch = imported.json()["batch_id"]
        path = f"{project_url}/batches/{batch}/workspace/canvases"
        editors = [str(uuid4()) for _ in range(6)]
        molfile = Chem.MolToMolBlock(Chem.MolFromSmiles("[*:1]Oc1ccc(F)cc1"), forceV3000=True)
        draft = dict(expected_head=None, sequence=1, choices={}, pins=[], molfile=molfile)
        for editor in editors[:2]:
            assert client.put(path, json={**draft, "editor": editor}).is_success
        newer = Chem.MolToMolBlock(Chem.MolFromSmiles("[*:1]Oc1ccc(Cl)cc1"), forceV3000=True)
        assert client.put(
            path, json={**draft, "editor": editors[0], "sequence": 2, "molfile": newer}
        ).is_success
        first = client.get(path + "?mode=provided").json()[0]["editor"]
        assert client.put(path, json={**draft, "editor": editors[0]}).status_code == 409
        for editor in editors[2:]:
            assert client.put(path, json={**draft, "editor": editor}).is_success
        assert client.put(path, json={**draft, "editor": str(uuid4()), "mode": "representative"}).is_success

    with local_client(root, tmp_path) as reopened:
        items = reopened.get(path + "?mode=provided").json()
        assert [item["editor"] for item in items] == list(reversed(editors[2:])) + editors[:1]
        assert first == editors[0]
        assert items[-1]["sequence"] == 2 and "Cl" in items[-1]["group"]["core"]
        assert all(item["updated"] == 1_800_000_000 for item in items)
        assert set(items[-1]) == {"editor", "updated", "sequence", "stale", "group", "pins", "mode"}
        assert len(reopened.get(path + "?mode=representative").json()) == 1
        state = reopened.get(project_url).json()
        assert not state["jobs"] and not state["versions"]


def test_canvas_preserves_legacy_ties_and_archive_cas_when_the_clock_goes_back(tmp_path, monkeypatch):
    monkeypatch.setattr(navigation, "now", lambda: 1_800_000_000)
    with local_client(tmp_path / "source", tmp_path) as client:
        project = post(client, "/api/projects", json={"name": "Legacy canvases"})["id"]
        project_url = f"/api/projects/{project}"
        batch = upload(client, project_url).json()["batch_id"]
        path = f"{project_url}/batches/{batch}/workspace/canvases"
        archive = f"{project_url}/batches/{batch}/workspace/archive"
        a, b = (str(uuid4()) for _ in range(2))
        molfile = Chem.MolToMolBlock(Chem.MolFromSmiles("[*:1]Oc1ccccc1"), forceV3000=True)
        draft = dict(expected_head=None, sequence=1, choices={}, pins=[], molfile=molfile)
        for editor in (a, b):
            assert client.put(path, json={**draft, "editor": editor}).is_success
        store = client.app.state.store
        with store.connection(write=True) as db:
            db.execute(
                "UPDATE workspace_canvases SET snapshot=json_remove(snapshot,'$._save_order','$.mode')"
            )
        original = client.get(path + "?mode=provided").json()
        assert [item["editor"] for item in original] == [b, a]
        archive_request = dict(
            identifier=a, canvas=True, archived=True, stamp=original[1]["updated"], sequence=1
        )
        monkeypatch.setattr(navigation, "now", lambda: 1_700_000_000)
        assert client.put(path, json={**draft, "editor": a, "sequence": 2}).is_success
        assert client.post(archive, json=archive_request).status_code == 409
        recent = client.get(path + "?mode=provided").json()
        assert [item["editor"] for item in recent] == [a, b]
        current = {**archive_request, "stamp": recent[0]["updated"], "sequence": 2}
        assert client.post(archive, json=current).is_success
        assert [item["editor"] for item in client.get(path + "?mode=provided").json()] == [b]
        assert client.post(archive, json={**current, "archived": False}).is_success
        assert client.get(path + "?mode=provided").json() == recent
