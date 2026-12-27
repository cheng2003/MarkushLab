"""A legacy review decision is protected, but must never vote as a hand-drawn example."""

import pytest

from markush.chemistry import normalize_markush_smiles
from markush.formulas.variable_attachment import diagram, validate_rule
from markush.storage import decode, encode
from markush.substituents.drawing import catalog
from markush.substituents.drawing.ownership import history_protection
from tests.support import workspace_v2
from tests.support.stage1_drawing import good, setup as setup_drawing, wait_job
from tests.support.workspace_assignments import setup
from tests.support.workspace_review import apply, save_first

lab = workspace_v2.lab
post = workspace_v2.post


@pytest.mark.parametrize("entry", ["cut", "assignment"])
def test_legacy_review_without_click_metadata_is_not_a_hand_drawn_lesson(lab, entry):
    client, root, _ = lab
    if entry == "cut":
        base = save_first(client, root)
        url = base + "/workspace/cuts"
        target = dict(line=2, group="手绘通式 1", slot="R1")
        action = post(client, url, json=target)["choices"][0]
        body = dict(**target, bond=action["bond"], scope="identical")
        ids = {"001", "002"}
    else:
        base, target = setup(client, root)
        url = base + "/workspace/assignments"
        action = post(client, url, json=target)["choices"][0]
        body = dict(**target, action=action["id"], lines=[r["line"] for r in action["rows"]])
        ids = {"03", "04"}
    saved = apply(client, base, post(client, url + "/preview", json=body))
    rules = good(client.get(root + "/revisions/" + saved))["revision"]["data"]
    (group,) = [g for g in rules["groups"] if ids <= g["assignments"].keys()]
    with client.app.state.store.connection(write=True) as db:
        action = "revision.workspace_" + entry
        assert (
            db.execute("SELECT count(*) FROM audit WHERE target=? AND action=?", (saved, action)).fetchone()[
                0
            ]
            == 1
        )
        source = catalog.history_for(db, saved)
        for key in ids:
            assert source[key]["source"] == saved
            source[key].pop("batch_source", None)
            source[key].pop("manual_confirmation", None)
        legacy = encode(source)
        db.execute("UPDATE stage1_drawing_history SET decisions=? WHERE revision_id=?", (legacy, saved))
        assert history_protection(group, source)[1] == ids
        audited = catalog.history_for(db, saved)
        assert history_protection(group, audited) == (ids, set())
        assert (
            db.execute(
                "SELECT decisions FROM stage1_drawing_history WHERE revision_id=?", (saved,)
            ).fetchone()[0]
            == legacy
        )
        for act in ("revision.batch_drawing", "unrelated.action"):
            db.execute("UPDATE audit SET action=? WHERE target=? AND action=?", (act, saved, action))
            assert catalog.history_for(db, saved) == source
            db.execute("UPDATE audit SET action=? WHERE target=? AND action=?", (action, saved, act))
        db.execute("UPDATE audit SET project_id='elsewhere' WHERE target=? AND action=?", (saved, action))
        assert catalog.history_for(db, saved) == source
        db.execute(
            "UPDATE audit SET project_id=? WHERE target=? AND action=?", (root.split("/")[-1], saved, action)
        )
    prior = post(client, base + "/restore?expected_head=" + saved)
    workspace_v2.wait(client, root + "/jobs/" + prior["job_id"])
    restored = post(client, root + "/revisions/" + saved + "/restore?expected_head=" + prior["revision_id"])
    workspace_v2.wait(client, root + "/jobs/" + restored["job_id"])
    with client.app.state.store.connection() as db:
        copied = catalog.history_for(db, restored["revision_id"])
        assert history_protection(group, copied) == (ids, set())
        assert (
            decode(
                db.execute(
                    "SELECT decisions FROM stage1_drawing_history WHERE revision_id=?", (saved,)
                ).fetchone()[0]
            )
            == source
        )


def positioned(core, variable=False, site=9):
    formula = dict(core=normalize_markush_smiles(core), atom_choices={"X1": ["C"]} if variable else None)
    if variable:
        formula["x_sites"] = 1
    sketch = diagram(formula)
    end = next(e for e in sketch["ends"] if e["site"] == site)
    rule = dict(basis=sketch["basis"], ends=[{k: end[k] for k in ("site", "anchor", "targets")}])
    _, _, settings = validate_rule(formula, rule)
    return dict(formula, positions=settings.model_dump())


@pytest.mark.parametrize("variable", [True, False])
def test_positioned_shared_anchor_rechecks_old_cache_without_expiring_other_positions(
    lab, monkeypatch, variable
):
    client, root, _ = lab
    raw = "CC(F)NC1(CCO1)C#N" if variable else "CC(F)NC1(CC(NC(F)C)(C#N)C1)C#N"
    sample = f"ID,SMILES\n203a,{raw}\n203b,{raw}\n".encode()
    _, _, _, path = setup_drawing((client, root), sample)
    anchor = "[C:1]" if variable else "C"
    formula = positioned(f"CC([*:9])N{anchor}([*:4])([*:5])C#N", variable)
    unrelated = positioned("CC([*:9])NC#N")
    body = dict(formula, expected_head=None)
    body.pop("x_sites", None)
    with monkeypatch.context() as old:
        old.setattr(catalog, "_shared_anchor_ports", lambda *_: False)
        unchanged = catalog.catalog_version(unrelated)
        stale = good(client.post(path, json=body))["job_id"]
        wait_job(client, root, stale)
        draft = dict(
            job_id=stale, expected_head=None, individual=[], position="", excluded_ids=[], undo_ids=[]
        )
        token = good(client.post(path + "/draft", json=draft))["token"]
    assert catalog.catalog_version(unrelated) == unchanged
    current = good(client.post(path, json=body))["job_id"]
    assert current != stale and good(client.post(path, json=body))["job_id"] == current
    result = wait_job(client, root, current)
    if variable:
        assert set(result["stereo_rings"]) == {"203a", "203b"}
    else:
        assert any(
            all(
                option.get("ring_variants", {}).get(key)
                and all(v is None for v in option["ring_variants"][key].values())
                for key in ("203a", "203b")
            )
            for family in result["families"]
            for option in family["options"]
        )
    assert client.post(path + "/preview", json=dict(job_id=stale, expected_head=None)).status_code == 409
    snapshot = good(client.get(path + "/draft"))
    assert snapshot["token"] == token and snapshot["draft"] is None
    assert good(client.get(root))["project"]["head_id"] is None


@pytest.mark.parametrize("legacy", [False, True, "restored", "twice"])
def test_undo_and_recovery_follow_the_audited_origin_of_the_old_choice(lab, legacy):
    from tests.support.stage1_drawing import pick, save, start

    client, root, _ = lab
    _, _, _, path = setup_drawing((client, root))
    body, trial = start(client, root, path)
    first = save(client, path, dict(body, selections=[pick(trial, ["A", "B"])], excluded_ids=["C"]))
    body, _ = start(client, root, path, first)
    if not legacy:
        # Model an upgrade after the last trial and before the next user action.
        draft = dict(body, individual=[], position="", excluded_ids=["C"], undo_ids=[])
        token = good(client.post(path + "/draft", json=draft))["token"]
        with client.app.state.store.connection(write=True) as db:
            db.execute(
                "UPDATE audit SET action='revision.workspace_cut' WHERE target=? AND action='revision.batch_drawing'",
                (first,),
            )
        current, _ = start(client, root, path, first)
        assert current["job_id"] != body["job_id"]
        stale = good(client.get(path + "/draft"))
        assert stale["token"] == token and stale["draft"] is None
        assert client.post(path + "/preview", json=dict(body, undo_ids=["B"])).status_code == 409
        body = current
    second = save(client, path, dict(body, undo_ids=["B"]))
    if legacy is True:
        # Old coverage already contains the undo event, without the later provenance fields.
        with client.app.state.store.connection(write=True) as db:
            db.execute(
                "UPDATE audit SET action='revision.workspace_cut' WHERE target=? AND action='revision.batch_drawing'",
                (first,),
            )
    base = root + "/revisions/" + second
    events = good(client.get(base + "/workspace/variables"))["exceptions"]
    (event,) = [e for e in events if e["id"] == "B"]
    if not legacy:
        assert event["origin"] == "核对页调整"
    ticket = post(client, base + "/workspace/assignments/recover", json=dict(tokens=[event["token"]]))
    assert ticket["changes"][0]["result"] == "restored"
    restored = apply(client, base, ticket)
    if legacy in ("restored", "twice"):
        if legacy == "twice":
            body, _ = start(client, root, path, restored)
            second = save(client, path, dict(body, undo_ids=["B"]))
            base = root + "/revisions/" + second
            (event,) = [
                e for e in good(client.get(base + "/workspace/variables"))["exceptions"] if e["id"] == "B"
            ]
            restored = apply(
                client,
                base,
                post(client, base + "/workspace/assignments/recover", json=dict(tokens=[event["token"]])),
            )
        with client.app.state.store.connection(write=True) as db:
            old_rules = decode(db.execute("SELECT data FROM revisions WHERE id=?", (restored,)).fetchone()[0])
            old_history = catalog.history_for(db, restored)
            assert not old_history["B"].get("review_only")
            assert "B" in history_protection(old_rules["groups"][0], old_history)[1]
            db.execute(
                "UPDATE audit SET action='revision.workspace_cut' WHERE target=? AND action='revision.batch_drawing'",
                (first,),
            )
            payload = decode(
                db.execute(
                    "SELECT payload FROM jobs WHERE target=? AND kind='coverage'", (second,)
                ).fetchone()[0]
            )
            original = encode(payload)
            undo = next(e for e in payload["recovery"]["events"] if e["id"] == "B")

            def assert_unverified():
                records = catalog.history_for(db, restored)
                assert records["B"]["origin_unverified"]
                protected, taught = history_protection(old_rules["groups"][0], records)
                assert "B" in protected and "B" not in taught
                assert records["B"]["chosen"] == old_history["B"]["chosen"]
                # The diagnosis is a read-time projection only.
                original_history = decode(
                    db.execute(
                        "SELECT decisions FROM stage1_drawing_history WHERE revision_id=?", (restored,)
                    ).fetchone()[0]
                )
                assert "origin_unverified" not in original_history["B"]

            raw_history = db.execute(
                "SELECT decisions FROM stage1_drawing_history WHERE revision_id=?", (restored,)
            ).fetchone()[0]
            for field, value in (
                ("context", "another-scope"),
                ("source", "missing-version"),
                ("source", None),
            ):
                inconsistent = decode(raw_history)
                inconsistent["B"][field] = value
                db.execute(
                    "UPDATE stage1_drawing_history SET decisions=? WHERE revision_id=?",
                    (encode(inconsistent), restored),
                )
                assert_unverified()
            db.execute(
                "UPDATE stage1_drawing_history SET decisions=? WHERE revision_id=?", (raw_history, restored)
            )
            db.execute(
                "UPDATE audit SET action='lost-source' WHERE target=? AND action='revision.workspace_cut'",
                (first,),
            )
            assert_unverified()
            db.execute(
                "UPDATE audit SET action='revision.workspace_cut' WHERE target=? AND action='lost-source'",
                (first,),
            )
            db.execute(
                "UPDATE audit SET action='lost-recovery' WHERE target=? AND action='revision.workspace_recover'",
                (restored,),
            )
            assert_unverified()
            db.execute(
                "UPDATE audit SET action='revision.workspace_recover' WHERE target=? AND action='lost-recovery'",
                (restored,),
            )
            saved = db.execute(
                "SELECT payload FROM jobs WHERE target=? AND kind='coverage'", (restored,)
            ).fetchone()[0]
            opened = {**decode(saved), "recovery": {"events": [undo]}}
            db.execute(
                "UPDATE jobs SET payload=? WHERE target=? AND kind='coverage'", (encode(opened), restored)
            )
            assert not catalog.history_for(db, restored)["B"].get("review_only")
            assert_unverified()
            db.execute("UPDATE jobs SET payload=? WHERE target=? AND kind='coverage'", (saved, restored))
            for field, value in (
                ("source", restored),
                ("formula", "unrelated"),
                ("id", "C"),
                ("previous", []),
                ("previous", [{"parts": ["F[*:17]"]}]),
            ):
                wrong = {**undo, field: value}
                changed = {**payload, "recovery": {"events": [wrong]}}
                db.execute(
                    "UPDATE jobs SET payload=? WHERE target=? AND kind='coverage'", (encode(changed), second)
                )
                assert not catalog.history_for(db, restored)["B"].get("review_only")
                assert_unverified()
            for wrong in ([undo, undo], [], [dict(undo, previous=[{}])], [dict(undo, token=None)]):
                changed = {**payload, "recovery": {"events": wrong}}
                db.execute(
                    "UPDATE jobs SET payload=? WHERE target=? AND kind='coverage'", (encode(changed), second)
                )
                assert not catalog.history_for(db, restored)["B"].get("review_only")
                assert_unverified()
            db.execute("UPDATE jobs SET payload=? WHERE target=? AND kind='coverage'", (original, second))
    rules = good(client.get(root + "/revisions/" + restored))["revision"]["data"]
    with client.app.state.store.connection() as db:
        recovered = catalog.history_for(db, restored)
    protected, taught = history_protection(rules["groups"][0], recovered)
    assert "B" in protected and "B" not in taught


def test_blocked_positions_preserve_personal_scratch_version(lab):
    client, root, _ = lab
    _, _, _, path = setup_drawing((client, root))
    formula = positioned("[*:7][*:13].Fc1ccccc1[*:2]", site=2)
    assert catalog.catalog_version(formula) == f"{catalog.DRAW_VERSION}.blocked1"
    job = good(client.post(path, json=dict(formula, expected_head=None)))["job_id"]
    wait_job(client, root, job)
    draft = dict(
        job_id=job,
        expected_head=None,
        individual=[],
        position="",
        excluded_ids=[],
        undo_ids=[],
        instruction="保留本轮偏好",
    )
    token = good(client.post(path + "/draft", json=draft))["token"]
    snapshot = good(client.get(path + "/draft"))
    assert snapshot["token"] == token and snapshot["draft"]["instruction"] == "保留本轮偏好"


def test_formula_restored_and_renamed_before_upgrade_traces_only_its_own_cut(lab):
    client, root, _ = lab
    base = save_first(client, root)
    url = base + "/workspace/cuts"
    target = dict(line=2, group="手绘通式 1", slot="R1")
    choice = post(client, url, json=target)["choices"][0]
    saved = apply(
        client, base, post(client, url + "/preview", json=dict(**target, bond=choice["bond"], scope="one"))
    )
    current = root + "/revisions/" + saved
    rules = good(client.get(current))["revision"]["data"]
    (group,) = [g for g in rules["groups"] if "001" in g["assignments"]]
    # Let the old recovery finish without any of the new annotations.
    with client.app.state.store.connection(write=True) as db:
        before = catalog.history_for(db, saved)
        before["001"].pop("manual_confirmation", None)
        before["001"].pop("batch_source", None)
        db.execute(
            "UPDATE stage1_drawing_history SET decisions=? WHERE revision_id=?", (encode(before), saved)
        )
        db.execute(
            "UPDATE audit SET action='revision.batch_drawing' WHERE target=? AND action='revision.workspace_cut'",
            (saved,),
        )
    via = "/workspace/variables"
    removal = post(client, current + via + "/organize", json=dict(group=group["name"], only=False))
    removed = root + "/revisions/" + apply(client, current, removal)
    (event,) = good(client.get(removed + via))["removed_formulas"]
    plan = post(
        client, removed + via + "/restore-formula", json=dict(token=event["token"], name="已恢复通式")
    )
    restored = apply(client, removed, plan)
    from tests.support.stage1_test_actions import core_edit

    renamed = good(
        core_edit(
            client,
            root + "/revisions/" + restored + "/core",
            json=dict(group="已恢复通式", replacement=group["core"].replace("[*:1]", "[*:42]")),
        )
    )["revision_id"]
    renamed_base = root + "/revisions/" + renamed
    label = post(
        client, renamed_base + via + "/rename", json=dict(group="已恢复通式", slot="R42", label="L1")
    )
    relabeled = apply(client, renamed_base, label)
    label_base = root + "/revisions/" + relabeled
    before_expand = good(client.get(label_base))["revision"]["data"]
    (original,) = [g for g in before_expand["groups"] if g["name"] == "已恢复通式"]
    expanded = good(
        core_edit(
            client,
            label_base + "/core",
            json=dict(group="已恢复通式", replacement=original["core"].replace("F", "[*:44]")),
        )
    )["revision_id"]
    expansion_base = root + "/revisions/" + expanded
    expansion = good(client.get(expansion_base))["revision"]["data"]
    (old,) = [g for g in expansion["groups"] if g["name"] == "已恢复通式"]
    changed = good(
        core_edit(
            client,
            expansion_base + "/core",
            json=dict(group=old["name"], replacement=old["core"].replace("[*:42]", "[*:47]")),
        )
    )["revision_id"]
    repeated = good(
        core_edit(
            client,
            root + "/revisions/" + changed + "/core",
            json=dict(group=old["name"], replacement=old["core"]),
        )
    )["revision_id"]
    previous = post(client, renamed_base + "/restore?expected_head=" + repeated)
    workspace_v2.wait(client, root + "/jobs/" + previous["job_id"])
    copy = post(client, root + "/revisions/" + repeated + "/restore?expected_head=" + previous["revision_id"])
    workspace_v2.wait(client, root + "/jobs/" + copy["job_id"])
    history_copy = copy["revision_id"]
    previous = post(client, renamed_base + "/restore?expected_head=" + history_copy)
    workspace_v2.wait(client, root + "/jobs/" + previous["job_id"])
    second_copy = post(
        client, root + "/revisions/" + history_copy + "/restore?expected_head=" + previous["revision_id"]
    )
    workspace_v2.wait(client, root + "/jobs/" + second_copy["job_id"])
    with client.app.state.store.connection(write=True) as db:
        raw = catalog.history_for(db, restored)
        assert raw["001"]["source"] == restored and not raw["001"].get("review_only")
        assert catalog.history_for(db, expanded) == catalog.history_for(db, repeated)
        for row in (expanded, history_copy):
            ext = catalog.history_for(db, row)["001"]
            assert ext["source"] == restored and not ext.get("review_only")
            assert "F[*:44]" in ext["chosen"]
        after_label = catalog.history_for(db, relabeled)
        assert after_label["001"]["source"] == restored and not after_label["001"].get("review_only")
        remapped = catalog.history_for(db, renamed)
        assert remapped["001"]["source"] == restored and not remapped["001"].get("review_only")
        assert (
            remapped["001"]["drawing"] != raw["001"]["drawing"]
            and remapped["001"]["chosen"] != raw["001"]["chosen"]
        )
        # Both snapshots can be internally consistent while the restored
        # example still belongs to a different scope.
        from markush.substituents.drawing.identity import value_digest

        assert not raw["001"].get("origin_unverified")
        db.execute("SAVEPOINT other_scope")
        other = decode(db.execute("SELECT data FROM revisions WHERE id=?", (saved,)).fetchone()[0])
        other["scope"] = "open" if other["scope"] != "open" else "finite"
        before["001"]["context"] = value_digest([other["batch_id"], other["scope"], other["claims"]])
        db.execute("UPDATE revisions SET data=? WHERE id=?", (encode(other), saved))
        db.execute(
            "UPDATE stage1_drawing_history SET decisions=? WHERE revision_id=?", (encode(before), saved)
        )
        for rev in (restored, renamed, second_copy["revision_id"]):
            unverified = catalog.history_for(db, rev)["001"]
            assert unverified.get("origin_unverified") and unverified["chosen"]
        db.execute("ROLLBACK TO other_scope")
        db.execute("RELEASE other_scope")
        assert catalog.history_for(db, restored) == raw
        db.execute(
            "UPDATE audit SET action='revision.workspace_cut' WHERE target=? AND action='revision.batch_drawing'",
            (saved,),
        )
        assert catalog.history_for(db, restored)["001"].get("review_only")
        assert catalog.history_for(db, renamed)["001"].get("review_only")
        assert catalog.history_for(db, relabeled)["001"].get("review_only")
        assert catalog.history_for(db, expanded)["001"].get("review_only")
        assert catalog.history_for(db, repeated)["001"].get("review_only")
        assert catalog.history_for(db, history_copy)["001"].get("review_only")
        assert catalog.history_for(db, second_copy["revision_id"])["001"].get("review_only")
        db.execute(
            "UPDATE audit SET target=json_set(target,'$.restored_from',?) WHERE action='revision.restore_source' AND json_extract(target,'$.revision_id')=?",
            (renamed, history_copy),
        )
        assert not catalog.history_for(db, history_copy)["001"].get("review_only")
        assert catalog.history_for(db, history_copy)["001"]["origin_unverified"]
        db.execute("DELETE FROM audit WHERE action='revision.restore_source'")
        assert catalog.history_for(db, history_copy)["001"].get("review_only")
        assert catalog.history_for(db, second_copy["revision_id"])["001"].get("review_only")
        db.execute("UPDATE revisions SET parent_id=id WHERE id=?", (expanded,))
        assert not catalog.history_for(db, expanded)["001"].get("review_only")
        assert catalog.history_for(db, expanded)["001"]["origin_unverified"]
        assert not catalog.history_for(db, history_copy)["001"].get("review_only")
        assert catalog.history_for(db, history_copy)["001"]["origin_unverified"]
        db.execute("UPDATE revisions SET parent_id=? WHERE id=?", (relabeled, expanded))
        for mismatch in (
            dict(state={**remapped["001"]["state"], "formula": {"x_sites": 1}}),
            dict(state={**remapped["001"]["state"], "formula": {"core": "not-a-formula"}}),
            dict(source=saved + "-missing"),
            dict(chosen=raw["001"]["chosen"]),
            dict(drawing="unrelated"),
        ):
            bad = {**remapped, "001": {**remapped["001"], **mismatch}}
            db.execute(
                "UPDATE stage1_drawing_history SET decisions=? WHERE revision_id=?", (encode(bad), renamed)
            )
            assert not catalog.history_for(db, renamed)["001"].get("review_only")
        db.execute(
            "UPDATE stage1_drawing_history SET decisions=? WHERE revision_id=?", (encode(remapped), renamed)
        )
        assert (
            decode(
                db.execute(
                    "SELECT decisions FROM stage1_drawing_history WHERE revision_id=?", (renamed,)
                ).fetchone()[0]
            )
            == remapped
        )
        assert (
            decode(
                db.execute(
                    "SELECT decisions FROM stage1_drawing_history WHERE revision_id=?", (restored,)
                ).fetchone()[0]
            )
            == raw
        )
