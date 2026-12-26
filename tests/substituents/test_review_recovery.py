"""Stage 7. Preserve source lines, actual fragment ownership and optimistic concurrency."""
from tests.support.feedback_1222 import CORE, SERIES
from tests.support.feedback_details import document
from tests.support.feedback_followup import append_drawing, make_rows
from tests.support.stage1_drawing import pick, save, setup, start
from tests.support.workspace_review import apply, save_first
from tests.support.workspace_v2 import lab, post, upload


def view(client, base):
    response = client.get(base+"/workspace/variables")
    assert response.is_success, response.text[:200]
    return response.json()


def test_record_and_project_preferences_inherit_without_hiding_other_issues(lab):
    client, root, _ = lab
    base = save_first(client, root, make_rows(["CC(Br)C#N", "C[C@H](Br)C#N", "CC(F)C#N", "CCC(C)CO"]),
                      "CC([*:12])C#N")
    path = base+"/workspace/variables"
    before = view(client, base)
    one, explicit, other, missing = (r["line"] for r in before["rows"])

    def change(scope, generation, skip, lines=(), reset=False, status=200):
        result = client.put(path+"/stereo", json=dict(scope=scope, generation=generation, skip=skip,
                                                      lines=list(lines), reset=reset))
        assert result.status_code == status, result.text[:200]
        return result.json()

    first = change("records", 0, True, [one])
    assert [r["status"] for r in first["rows"]] == ["skipped", "verified", "review", "unassigned"]
    change("project", 0, True, status=409)
    change("records", 1, True, [other, missing], status=409)
    change("records", 1, True, [explicit], status=409)
    change("records", 1, True, [other, other], status=409)
    assert view(client, base) == first
    word, _ = document(client.post(path+"/word", json=dict(digest=first["digest"], variables=["0/R12"])))
    assert "已跳过构型提醒 1 条（原始构型未指定），编号 001" in word
    assert "整批待核对 2 条" in word
    change("records", 1, False, [one])
    project = change("project", 2, True)
    assert project["counts"]["skipped"] == 1 and project["rows"][2]["status"] == "skipped"
    assert change("batch", 3, False)["counts"]["skipped"] == 0
    assert change("batch", 4, False, reset=True)["counts"]["skipped"] == 1
    assert change("records", 5, False, [one], reset=True)["counts"]["skipped"] == 2
    assert change("project", 6, False)["rows"] == before["rows"]


def test_lesson_restore_uses_original_parts_and_leaves_ambiguous_exclusion_pending(lab):
    client, root, _ = lab
    _, _, _, path = setup((client, root))
    body, trial = start(client, root, path)
    first = save(client, path, dict(body, selections=[pick(trial, ["A", "B"])], excluded_ids=["C"]))
    body, _ = start(client, root, path, first)
    second = save(client, path, dict(body, undo_ids=["B"]))
    base = root+"/revisions/"+second
    before = view(client, base)
    events = before["exceptions"]
    assert [(e["id"], e["disposition"]) for e in events] == [("B", "undo"), ("C", "excluded")]
    assert events[0]["time"] and events[0]["previous"][0]["parts"]
    args = dict(tokens=[e["token"] for e in events])
    url = base+"/workspace/assignments/recover"
    assert client.post(url, json=dict(tokens=args["tokens"]*2)).status_code == 409
    preview = post(client, url, json=args)
    assert [r["result"] for r in preview["changes"]] == ["restored", "pending"]
    assert view(client, base) == before
    current = root+"/revisions/"+apply(client, base, preview)
    after = view(client, current)
    assert after["exceptions"] == []
    assert [r["status"] for r in after["rows"]] == ["verified", "verified", "ambiguous"]
    values = {v["term"] for c in after["variables"] for v in c["values"] if "B" in v["ids"]}
    assert values == {"R17=C([*:1])[*:17]", "R26=[*:1]-[*:2]", "R32=N[*:2]"}
    assert client.post(url, json=args).status_code == 409
    assert client.post(current+"/workspace/assignments/recover", json=args).status_code == 409


def two_formulas(client, root):
    batch = upload(client, root, SERIES+"005,COc1ccc(F)cc1\n006,CCOc1ccc(F)cc1\n").json()["batch_id"]
    first = append_drawing(client, root, batch, CORE)
    return root+"/revisions/"+append_drawing(client, root, batch, "[*:1]Oc1ccc(F)cc1", first)


def test_remove_rename_and_restore_one_formula_protects_later_version(lab):
    client, root, _ = lab
    base = two_formulas(client, root)
    a, b = [d["name"] for d in view(client, base)["diagrams"]]
    url = "/workspace/variables/"
    plan = post(client, base+url+"organize", json=dict(group=b, only=False))
    assert [(c["id"], c["after"]) for c in plan["changes"]] == [("005", []), ("006", [])]
    removed = root+"/revisions/"+apply(client, base, plan)
    archived, = view(client, removed)["removed_formulas"]
    assert archived["name"] == b
    body = dict(token=archived["token"])
    stale = post(client, removed+url+"restore-formula", json=body)
    rename = post(client, removed+url+"rename-formula", json=dict(group=a, name=b))
    changed = root+"/revisions/"+apply(client, removed, rename)
    assert client.post(removed+"/changes/apply", json=dict(preview_id=stale["preview_id"], choice="strict",
                                                           confirmed=True)).status_code == 409
    assert client.post(changed+url+"restore-formula", json=body).status_code == 409
    fresh = post(client, changed+url+"restore-formula", json=dict(body, name="含氟醚"))
    after = view(client, root+"/revisions/"+apply(client, changed, fresh))
    assert not after["removed_formulas"]
    assert [r["groups"] for r in after["rows"]] == [[b]]*4 + [["含氟醚"]]*2
    assert all(r["rebuilt"] for r in after["rows"])


def test_mapping_candidates_and_two_color_source_are_real_atoms(lab):
    from tests.support.stage_01 import save_rules
    client, root, _ = lab
    batch = upload(client, root, "ID,SMILES\nA,Fc1ccccc1\n").json()["batch_id"]
    group = dict(core="Fc1cc([*:1])cc([*:2])c1", name="芳环",
                 assignments={"A": ["[H][*:1]", "[H][*:2]"]})
    revision, _ = save_rules(client, root, batch, [group])
    base = root+"/revisions/"+revision
    cell, = view(client, base)["rows"][0]["cells"]["0/R1"]
    assert cell["alignment"] == "ambiguous" and cell["atoms"] == cell["attachments"] == []
    assert [e["attachment_atoms"] for e in cell["mapping_examples"]] == [[3], [5]]
    sites = client.get(base+"/workspace/figures/0").json()["sites"]
    assert len(sites) == 2 and all(len(s["anchors"]) == 1 for s in sites)
    svg = client.get("/api/structure", params=dict(smiles="CCO", fragment="2", anchors="1",
                                                  monochrome="true")).text
    assert "class='atom-2'" in svg and "class='atom-1'" in svg
    assert "#7C" in svg.upper() and "#FFBC" in svg.upper()


def test_private_draft_removal_and_name_never_replace_a_revision(lab):
    from tests.support.workspace_v2 import wait
    client, root, password = lab
    current = save_first(client, root)
    head = current.rsplit("/", 1)[-1]
    batch = client.get(root+"/workspace").json()["batch"]["id"]
    path = root+"/batches/"+batch
    job = post(client, path+"/drawing", json=dict(core="[*:1]Oc1ccc(F)cc1", expected_head=head))
    wait(client, root+"/jobs/"+job["job_id"])
    ideas = path+"/workspace/ideas"
    token = post(client, ideas, json=dict(name="备选", job_id=job["job_id"], expected_head=head))["id"]
    idea, = client.get(ideas).json()
    args = dict(original="备选", name="方案甲", stamp=idea["created"], expected_head=head)
    assert client.put(ideas+"/"+token, json=args).is_success
    archive = dict(identifier=token, canvas=False, archived=True, stamp=args["stamp"],
                   original="备选", expected_head=head)
    assert client.post(path+"/workspace/archive", json=archive).status_code == 409
    archive["original"] = "方案甲"
    post(client, path+"/workspace/archive", json=archive)
    assert client.get(ideas).json()[0]["archived"]
    archive["archived"] = False
    post(client, path+"/workspace/archive", json=archive)
    assert not client.get(ideas).json()[0].get("archived")
    assert client.get(root+"/workspace").json()["project"]["head_id"] == head
    assert client.put(root+"/members", json=dict(username="peer", role="editor")).is_success
    post(client, "/api/login", json=dict(username="peer", password=password))
    assert not client.get(ideas).json()
    assert client.post(path+"/workspace/archive", json=dict(archive, archived=True)).status_code == 409
    assert client.put(ideas+"/"+token, json=dict(args, original="方案甲", name="方案乙")).status_code == 409


def test_locked_formula_removal_and_duplicate_name_are_rejected(lab):
    client, root, _ = lab
    base = two_formulas(client, root)
    snapshot = view(client, base)
    a, b = [d["name"] for d in snapshot["diagrams"]]
    assert client.post(base+"/workspace/variables/rename-formula", json=dict(group=a, name=b)).status_code == 409
    post(client, base+"/assignment-decisions", json=dict(action="lock", lines=[snapshot["rows"][-1]["line"]]))
    head = client.get(root+"/workspace").json()["project"]["head_id"]
    path = root+"/revisions/"+head
    assert client.post(path+"/workspace/variables/organize", json=dict(group=b, only=False)).status_code == 409
    assert view(client, path)["rows"][-1]["locked"]


def test_mixed_removed_drawing_and_active_exclusion_do_not_cross_assign(lab):
    client, root, _ = lab
    batch = upload(client, root, SERIES+"005,COc1ccc(F)cc1\n006,CCOc1ccc(F)cc1\n").json()["batch_id"]
    path = root+"/batches/"+batch+"/drawing"
    body, _ = start(client, root, path, core=CORE)
    first = save(client, path, dict(body, excluded_ids=["001"]))
    body, _ = start(client, root, path, first, core="[*:1]Oc1ccc(F)cc1")
    second = save(client, path, dict(body, excluded_ids=["005"]))
    base = root+"/revisions/"+second
    a, b = [d["name"] for d in view(client, base)["diagrams"]]
    plan = post(client, base+"/workspace/variables/organize", json=dict(group=b, only=False))
    current = root+"/revisions/"+apply(client, base, plan)
    events = view(client, current)["exceptions"]
    assert [e["id"] for e in events] == ["001", "005"]
    assert events[0]["target"] == a and events[1]["target"] is None
    plan = post(client, current+"/workspace/assignments/recover", json=dict(tokens=[e["token"] for e in events]))
    assert plan["changes"][1]["result"] == "blocked"
    after = view(client, root+"/revisions/"+apply(client, current, plan))
    assert [e["id"] for e in after["exceptions"]] == ["005"]
    assert not after["rows"][4]["groups"]
    assert after["rows"][0]["rebuilt"] or after["rows"][0]["status"] == "ambiguous"



def test_retained_ownership_is_not_an_unmatched_row_and_release_only_clears_exception(lab):
    from tests.support.stage_01 import save_rules
    from tests.support.stage1_drawing import BASE
    client, root, _ = lab
    _, _, batch, path = setup((client, root))
    old = dict(name="旧式", core=BASE.format("[*:17]"),
               assignments={"A":["OC[*:17]"], "B":["NC[*:17]"], "C":["OC[*:17]"]})
    original, _ = save_rules(client, root, batch, [old])
    body, trial = start(client, root, path, original)
    current = save(client, path, dict(body, selections=[pick(trial, ["A", "B"])], excluded_ids=["C"]))
    base = root+"/revisions/"+current
    before = view(client, base)
    assert before["rows"][2]["groups"] == ["旧式"] and before["rows"][2]["rebuilt"]
    event, = before["exceptions"]
    assert event["previous"] == event["retained"] == [{"name":"旧式", "parts":["OC[*:17]"]}]
    preview = post(client, base+"/workspace/assignments/recover", json=dict(tokens=[event["token"]]))
    assert preview["changes"][0]["result"] == "kept"
    after = view(client, root+"/revisions/"+apply(client, base, preview))
    assert not after["exceptions"]
    assert after["variables"] == before["variables"]


def test_older_drawing_and_missing_history_do_not_manufacture_a_lesson(lab):
    from markush.workspace_recovery import evidence
    from markush.storage import decode
    client, root, _ = lab
    _, _, batch, path = setup((client, root))
    body, trial = start(client, root, path)
    first = save(client, path, dict(body, selections=[pick(trial, ["A", "B", "C"])]))
    body, _ = start(client, root, path, first)
    second = save(client, path, dict(body, undo_ids=["B"]))
    base = root+"/revisions/"+second
    name = view(client, base)["diagrams"][0]["name"]
    changed = post(client, base+"/workspace/variables/rename-formula", json=dict(group=name, name="已复核通式"))
    latest = apply(client, base, changed)
    current = root+"/revisions/"+latest
    event, = view(client, current)["exceptions"]
    assert event["target"] == "已复核通式" and not event["same"]
    plan = post(client, current+"/workspace/assignments/recover", json=dict(tokens=[event["token"]]))
    assert plan["changes"][0]["result"] == "pending"
    with client.app.state.store.connection(write=True) as db:
        # Simulate the legacy payload, keeping only the existing deferred entry.
        db.execute("UPDATE jobs SET payload=json_remove(payload,'$.recovery') WHERE kind='coverage' AND target=?",
                   (latest,))
        project = root.rsplit("/", 1)[1]
        rules = decode(db.execute("SELECT data FROM revisions WHERE id=?", (latest,)).fetchone()[0])
        records = decode(db.execute("SELECT records FROM batches WHERE id=?", (batch,)).fetchone()[0])
        old, = evidence(db, project, latest, rules, records)["exceptions"]
        assert old["time"] is old["previous"] is old["group"] is None and not old["same"]
    preview = post(client, current+"/workspace/assignments/recover", json=dict(tokens=[old["token"]]))
    assert preview["changes"][0]["result"] == "pending"
    after = view(client, root+"/revisions/"+apply(client, current, preview))
    assert after["rows"][1]["status"] == "ambiguous" and not after["exceptions"]


def test_peer_saving_first_invalidates_preview_and_removing_access_blocks_replay(lab):
    from fastapi.testclient import TestClient
    from tests.support.workspace_v2 import HEADERS
    client, root, password = lab
    base = two_formulas(client, root)
    a, b = [d["name"] for d in view(client, base)["diagrams"]]
    path = base+"/workspace/variables/"
    assert client.put(root+"/members", json=dict(username="peer", role="editor")).is_success
    other = TestClient(client.app, headers=HEADERS)
    post(other, "/api/login", json=dict(username="peer", password=password))
    old = post(client, path+"organize", json=dict(group=b, only=False))
    rename = post(other, path+"rename-formula", json=dict(group=a, name="新名称"))
    head = apply(other, base, rename)
    args = dict(choice="strict", confirmed=True, preview_id=old["preview_id"])
    assert client.post(base+"/changes/apply", json=args).status_code == 409
    assert client.get(root+"/workspace").json()["project"]["head_id"] == head
    current = root+"/revisions/"+head
    with client.app.state.store.connection(write=True) as db:
        db.execute("DELETE FROM members WHERE project_id=? AND user_id=(SELECT id FROM users WHERE username=?)",
                   (root.rsplit("/", 1)[1], "peer"))
    assert other.get(current+"/workspace/variables").status_code == 404
    assert other.post(current+"/workspace/variables/organize", json=dict(group=b, only=False)).status_code == 404
    other.close()


def test_reused_name_cannot_retarget_an_exclusion_on_an_archived_formula(lab):
    client, root, _ = lab
    batch = upload(client, root, SERIES+"005,COc1ccc(F)cc1\n006,CCOc1ccc(F)cc1\n").json()["batch_id"]
    first = append_drawing(client, root, batch, CORE)
    path = root+"/batches/"+batch+"/drawing"
    body, _ = start(client, root, path, first, core="[*:1]Oc1ccc(F)cc1")
    second = save(client, path, dict(body, excluded_ids=["005"]))
    base = root+"/revisions/"+second
    a, b = [d["name"] for d in view(client, base)["diagrams"]]
    removed = post(client, base+"/workspace/variables/organize", json=dict(group=b, only=False))
    base = root+"/revisions/"+apply(client, base, removed)
    change = post(client, base+"/workspace/variables/rename-formula", json=dict(group=a, name=b))
    current = root+"/revisions/"+apply(client, base, change)
    event, = view(client, current)["exceptions"]
    assert event["target"] is None
    result = post(client, current+"/workspace/assignments/recover", json=dict(tokens=[event["token"]]))
    assert result["changes"][0]["result"] == "blocked" and result["preview_id"] is None



def test_last_withdrawn_lesson_can_restore_its_drawing_without_overwriting_others(lab):
    from tests.support.stage_01 import save_rules
    from tests.support.stage1_drawing import BASE
    client, root, _ = lab
    _, _, batch, path = setup((client, root))
    old = dict(name="旧式", core=BASE.format("[*:17]"),
               assignments={"A":["OC[*:17]"], "B":["NC[*:17]"], "C":["OC[*:17]"]})
    first, _ = save_rules(client, root, batch, [old])
    body, trial = start(client, root, path, first)
    chosen = save(client, path, dict(body, selections=[pick(trial, ["B"])]))
    body, _ = start(client, root, path, chosen)
    undone = save(client, path, dict(body, undo_ids=["B"]))
    base = root+"/revisions/"+undone
    before = view(client, base)
    event, = before["exceptions"]
    assert event["disposition"] == "undo" and [r["groups"] for r in before["rows"]] == [["旧式"]]*3
    plan = post(client, base+"/workspace/assignments/recover", json=dict(tokens=[event["token"]]))
    assert plan["changes"][0]["result"] == "restored"
    restored = view(client, root+"/revisions/"+apply(client, base, plan))
    assert [r["groups"] for r in restored["rows"]] == [["旧式"], [event["group"]], ["旧式"]]
    assert len(restored["diagrams"]) == 2 and all(r["rebuilt"] for r in restored["rows"])


def test_manual_newer_assignment_takes_precedence_when_restoring_a_formula(lab):
    from tests.support.stage_01 import save_rules
    client, root, _ = lab
    base = two_formulas(client, root)
    group, other = client.get(base).json()["revision"]["data"]["groups"]
    plan = post(client, base+"/workspace/variables/organize", json=dict(group=other["name"], only=False))
    removed = apply(client, base, plan)
    current = root+"/revisions/"+removed
    archived, = view(client, current)["removed_formulas"]
    batch = client.get(root+"/workspace").json()["batch"]["id"]
    newer = dict(name="新手工归属", core="[*:9]c1ccc(F)cc1", assignments={"005":["CO[*:9]"]})
    version, _ = save_rules(client, root, batch, [group, newer], parent=removed)
    changed = root+"/revisions/"+version
    fresh = post(client, changed+"/workspace/variables/restore-formula", json=dict(token=archived["token"]))
    assert [c["result"] for c in fresh["changes"]] == ["kept", "restored"]
    after = view(client, root+"/revisions/"+apply(client, changed, fresh))
    assert [r["groups"] for r in after["rows"][-2:]] == [["新手工归属"], [other["name"]]]
    assert next(c for c in after["variables"] if c["slot"] == "R9")["values"][0]["term"] == "CO[*:9]"


def test_stereo_preferences_cannot_suppress_search_or_calculation_failures(lab):
    from copy import deepcopy
    from markush.workspace_review import review_data
    from markush.work import calculate
    client, root, _ = lab
    base = save_first(client, root, make_rows(["CC(Br)C#N", "CC(F)C#N", "CCC(C)CO"]), "CC([*:12])C#N")
    version = client.get(base).json()
    records = client.get(root+"/workspace").json()["batch"]["records"]
    rules = version["revision"]["data"]
    verified = calculate(records, rules, [], lambda _: None)
    for code in ["stereo_conflict", "timeout", "mapping_limit", "search_limited", "calculation_failed"]:
        result = deepcopy(verified)
        result["stereo_preference"] = dict(skip=True, generation=1, records={str(r["line"]):True for r in records})
        result["validation"]["issues"].append(dict(line=records[0]["line"], reason=code, code=code))
        result["deferred"] = {"003":dict(line=records[2]["line"], disposition="unmatched", reason=code, code=code)}
        rows = review_data(records, rules, result, [])["rows"]
        assert rows[0]["status"] == "review" and code in rows[0]["reasons"]
        assert rows[1]["status"] == "skipped" and rows[2]["status"] not in ("verified", "skipped")
        assert rows[2]["code"] == code



def test_edited_site_number_requires_new_mapping_instead_of_reusing_old_terms(lab):
    from tests.support.stage_01 import save_rules
    client, root, _ = lab
    batch = upload(client, root).json()["batch_id"]
    path = root+"/batches/"+batch+"/drawing"
    body, _ = start(client, root, path, core="[*:1]Oc1ccc(F)cc1")
    first = save(client, path, dict(body, excluded_ids=["001"]))
    original = root+"/revisions/"+first
    group, = client.get(original).json()["revision"]["data"]["groups"]
    group["core"] = "[*:9]Oc1ccc(F)cc1"
    group["assignments"] = {id: [p.replace("[*:1]", "[*:9]") for p in parts]
                            for id, parts in group["assignments"].items()}
    revised, _ = save_rules(client, root, batch, [group], parent=first)
    base = root+"/revisions/"+revised
    event, = view(client, base)["exceptions"]
    assert not event["same"] and event["target"] == group["name"]
    plan = post(client, base+"/workspace/assignments/recover", json=dict(tokens=[event["token"]]))
    assert plan["changes"][0]["result"] == "matched"
    after = view(client, root+"/revisions/"+apply(client, base, plan))
    assert not after["exceptions"]
    column, = after["variables"]
    assert column["slot"] == "R9"
    assert [v["term"] for v in column["values"] if "001" in v["ids"]] == ["C[*:9]"]



def test_retaining_an_old_assignment_never_hides_a_new_search_failure(lab):
    from markush.workspace_review import review_data
    from markush.work import calculate
    client, root, _ = lab
    base = save_first(client, root, make_rows(["CC(Br)C#N", "CC(F)C#N"]), "CC([*:12])C#N")
    records = client.get(root+"/workspace").json()["batch"]["records"]
    rules = client.get(base).json()["revision"]["data"]
    verified = calculate(records, rules, [], lambda _: None)
    for code in ["calculation_failed", "mapping_limit", "timeout", "search_limited", "stereo_conflict", "ownership_pending"]:
        attempt = dict(id="001", line=records[0]["line"], status="unmatched", reason="试算未完成",
                       code=code, retained=[rules["groups"][0]["name"]])
        result = dict(verified, drawing_summary=dict(rows=[attempt]), stereo_preference=dict(generation=1, skip=True))
        first, second = review_data(records, rules, result, [])["rows"]
        assert first["rebuilt"] and first["status"] == "review" and first["code"] == code
        assert first["reasons"] == ["试算未完成"] and second["status"] == "skipped"
