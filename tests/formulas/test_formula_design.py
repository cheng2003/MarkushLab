import json
from time import monotonic

from markush import stage1_assist, workbuddy_sdk
from markush.chemistry import import_csv, molecule, propose
from markush.formula_design import public_result
from markush.total_formula import find_placements, propose_total_formula, reference_alignment

from tests.support.stage_01 import good, project_client, save_rules, wait_job


def macro_series(*, unusual=False):
    molecules = [x+"c1ccc(C(=O)N2CCCC"+y+"CCCCCC2)cc1" for y in ("N", "O") for x in ("F", "Cl", "Br")]
    if unusual:
        molecules.append("CCO")
    return ("id,SMILES\n" + "".join(f"S{i},{m}\n" for i, m in enumerate(molecules))).encode()


def setup(client, project, unusual=False):
    uploaded = good(client.post(project+"/imports", files={"file": ("input.csv", macro_series(unusual=unusual), "text/csv")}))
    groups = [g for c in wait_job(client, project, uploaded["job_id"])["candidates"] for g in c["groups"]]
    revision, _ = save_rules(client, project, uploaded["batch_id"], groups)
    route = f"{project}/revisions/{revision}/total-formula"
    job = good(client.post(route))["job_id"]
    return route, job, wait_job(client, project, job)


def test_measure_limits_and_keep_unassessed_rows():
    rows = import_csv(macro_series())
    mols = [molecule(r["key"]) for r in rows]
    alignment = reference_alignment(rows, mols, monotonic()-1)
    assert alignment["states"].count("not_started") == 5
    assert propose_total_formula(rows, time_limit=0)["status"] == "search_limited"
    target = molecule("c1ccccc1")
    for query, limit, seconds, expected in (("cc", 1, 2, "match_limit"), ("N", 8, 2, "no_match"),
                                            ("C", 8, -1, "timeout"), ("c1ccccc1", 50, 2, "invalid_boundary")):
        info = {}
        from rdkit import Chem
        assert not find_placements(target, target, Chem.MolFromSmarts(query), monotonic()+seconds,
                                   max_matches=limit, diagnostics=info)
        assert info["reason"] == expected


def test_partial_decomposition_does_not_discard_other_members():
    from markush.chemistry import validate_candidates
    rows = import_csv(b"id,SMILES\nA,NCOCC(F)C(Cl)OC\nB,NCSCC(Br)C(F)OC\nC,NCSCC(O)C(Br)OC",
                      retain_unspecified=True)
    result = propose(rows)
    validate_candidates(rows, result)
    assert not any(c.get("validation_fallback") for c in result)
    assert sorted(len(g["assignments"]) for c in result for g in c["groups"]) == [1, 2]
    assert next(c for c in result if c.get("separate_reason"))["input_ids"] == ["A"]


def test_second_common_ring_not_hidden_inside_a_large_r_to_avoid_one_extra_structure():
    cores = [f"{alkyl}c1ccc({halogen})c(-c2ccccn2)c1" for alkyl in ("C", "CC")
             for halogen in ("F", "Cl", "Br") if (alkyl, halogen) != ("CC", "Br")]
    rows = import_csv(("id,SMILES\n"+"".join(f"{i},{s}\n" for i,s in enumerate(cores))).encode())
    chosen = propose_total_formula(rows)
    summary = chosen["summary"]
    assert summary["verified"] == 5 and summary["extra"] == 1 and not summary["clean"]
    assert summary["validation"] == "expanded" and "多出 1" in summary["reason"]
    assert molecule(chosen["group"]["core"]).GetRingInfo().NumRings() == 2
    assert chosen["designs"][0]["summary"]["clean"]
    limited = propose_total_formula(rows, limits=True)
    assert limited["summary"]["clean"] and not limited["summary"]["extra"]
    assert molecule(limited["group"]["core"]).GetRingInfo().NumRings() == 2


def test_rank_whole_ring_above_expanded_alternative_and_keep_it_in_deep_search():
    records = import_csv(macro_series())
    result = propose_total_formula(records)
    assert result["summary"]["clean"] and result["summary"]["largest_ring"] == 12
    assert result["metrics"]["x_sites"] == 1 and result["metrics"]["max_fragment_atoms"] == 1
    assert any(d["summary"]["extra"] > 0 and not d["summary"]["clean"] for d in result["designs"])
    assert "_resume" not in public_result(result)
    assert all("groups" not in d for d in public_result(result)["designs"])
    previous = json.loads(json.dumps(result))
    deep = propose_total_formula(records, deep=True, previous=previous)
    assert deep["search"]["mode"] == "deep" and deep["search"]["reused_rows"] > 0
    assert deep["summary"]["clean"] and deep["summary"]["largest_ring"] == 12
    changed = propose_total_formula([{**r, "id": "z"+r["id"]} for r in records], deep=True, previous=previous)
    assert not changed["search"]["reused_rows"]


def test_chain_length_closure_compares_chemical_ring_size():
    source = [x+"c1ccc(C(=O)N2CCCCO"+"C"*n+"2)cc1" for x in ("F","Cl","Br") for n in (6,7,8)]
    rows = import_csv(("id,SMILES\n"+"".join(f"S{i},{v}\n" for i,v in enumerate(source))).encode())
    result = propose_total_formula(rows)
    assert result["summary"]["largest_ring"] == 12 and result["kind"] == "ring_length"
    assert result["summary"]["clean"] and result["summary"]["verified"] == 9


def test_partial_merge_keeps_outlier_and_saves_only_after_current_preview(project_client):
    client, project = project_client
    route, job, result = setup(client, project, True)
    assert "_resume" not in result and result["search"]["merge_steps"]
    design = next(d for d in result["designs"] if d["kind"] == "merged")
    assert design["summary"]["group_count"] == 2 and design["summary"]["verified"] == 7
    path = route+"/designs/"+design["id"]
    assert client.get(path, params={"job_id":"old"}).status_code == 409
    preview = good(client.get(path, params={"job_id":job}))
    assert preview["check"]["verified"] == 7 and not preview["blocked"]
    data = {"job_id":job,"preview":preview["preview"]}
    assert client.post(path,json={**data,"preview":"0"*64}).status_code == 409
    assert client.post(path,json={**data,"groups":[]}).status_code == 422
    saved = good(client.post(path,json=data))
    assert saved["scheme"] == "grouped"
    version = good(client.get(project+"/revisions/"+saved["revision_id"]))
    assert version["revision"]["reviewed_at"] is None
    assert version["revision"]["parent_id"] == route.split("/")[-2]
    assert len(version["job"]["result"]["verified_ids"]) == 7
    assert client.post(path,json=data).status_code == 409


def test_deep_analysis_invalidates_old_preview_and_rejects_expanded_variant(project_client):
    client, project = project_client
    route, job, result = setup(client, project)
    other = next(d for d in result["designs"] if d["summary"]["extra"])
    path = route+"/designs/"+other["id"]
    preview = good(client.get(path,params={"job_id":job}))
    assert preview["blocked"]
    assert client.post(path,json={"job_id":job,"preview":preview["preview"]}).status_code == 409
    primary = route+"/designs/primary"
    preview = good(client.get(primary, params={"job_id":job}))
    new = good(client.post(route+"?deep=true"))["job_id"]
    assert new != job
    result = wait_job(client,project,new)
    assert result["search"]["reused_rows"] and "_resume" not in result
    assert client.post(primary,json={"job_id":job,"preview":preview["preview"]}).status_code == 409
    assert good(client.get(project))["project"]["head_id"] == route.split("/")[-2]


def test_refine_is_explicit_and_rechecks_current_access(project_client, monkeypatch):
    client, project = project_client
    route, _, result = setup(client, project)
    assert result["summary"]["clean"]
    path = route + "/assist"
    monkeypatch.setattr(stage1_assist, "available", lambda: True)
    calls = []

    def refine(records, progress, *, instruction, before_send, context=None):
        assert context["comparison"]["group_count"] == 2
        assert before_send() and instruction == "保留闭环"
        calls.append(len(records))
        return {"status":"no_candidate", "message":"未找到", "model_call":{"attempts":1}}

    monkeypatch.setattr(stage1_assist, "refine", refine)
    assert client.post(path).status_code == 409
    assert client.post(path,json={"confirmed":False}).status_code == 409
    assert client.post(path,json={"confirmed":1}).status_code == 422
    assert client.post(path,json={"confirmed":True,"instruction":"项目名 abc"}).status_code == 422
    job = good(client.post(path,json={"confirmed": True, "instruction":"保留闭环"}))["job_id"]
    client.app.state.worker.once(assisted=True)
    assert wait_job(client,project,job)["status"] == "no_candidate"
    assert calls == [6]
    with client.app.state.store.connection(write=True) as db:
        db.execute("UPDATE jobs SET status='failed' WHERE id=?", (job,))
    assert client.post(project+"/jobs/"+job+"/retry").status_code == 409


def test_queue_slot_rechecks_consent_before_provider(monkeypatch):
    import pytest
    monkeypatch.setattr(workbuddy_sdk, "api_keys", lambda: ["test"])
    monkeypatch.setattr(workbuddy_sdk, "available", lambda: True)
    monkeypatch.setattr(workbuddy_sdk, "_stage1_request", lambda *args: pytest.fail("sent stale job"))
    monkeypatch.delenv("MARKUSH_LOCAL_ONLY", raising=False)  # provider is stubbed above
    with pytest.raises(workbuddy_sdk.WorkBuddySDKError, match="停止发送"):
        workbuddy_sdk.complete("test", profile="standard", before_send=lambda: False)


def test_preview_cache_coalesces_reads_and_discards_errors():
    import pytest
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from markush.stage1_api.formulas import _FormulaPreviews

    cache = _FormulaPreviews()
    started, release = Event(), Event()

    def compute():
        started.set()
        assert release.wait(5)
        return {"draft": [1]}

    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(cache.get, "one", compute)
        assert started.wait(5)
        second = pool.submit(cache.get, "one", lambda: pytest.fail("duplicate check"))
        release.set()
        result = first.result()
        assert second.result() == result
        result["draft"].append(2)
        assert cache.get("one", None) == {"draft": [1]}
    with pytest.raises(ValueError):
        cache.get("two", lambda: int("bad"))
    assert cache.get("two", lambda: {"draft": [3]}) == {"draft": [3]}


def test_revoke_while_formula_request_waits_prevents_send(project_client, monkeypatch):
    from threading import Event

    client, project = project_client
    route, _, _ = setup(client, project)
    pid = project.rsplit("/", 1)[-1]
    entered, resume = Event(), Event()
    sent = []
    monkeypatch.setattr(stage1_assist, "available", lambda: True)

    def paused(records, progress, *, instruction, before_send, context):
        assert before_send()
        entered.set()
        assert resume.wait(15)
        if before_send():
            sent.append(True)
        return {"status": "no_candidate"}

    monkeypatch.setattr(stage1_assist, "refine", paused)
    body = {"confirmed": True, "instruction": "保留闭环"}
    job = good(client.post(route+"/assist", json=body))["job_id"]
    store = client.app.state.store
    try:
        assert entered.wait(10)
        assert good(client.post(route+"/assist", json=body))["job_id"] == job
        with store.connection(write=True) as db:
            membership = tuple(db.execute("SELECT * FROM members WHERE project_id=?", (pid,)).fetchone())
            db.execute("DELETE FROM members WHERE project_id=?", (pid,))
        resume.set()
        from time import sleep
        for _ in range(150):
            with store.connection() as db:
                status, result = db.execute("SELECT status,result FROM jobs WHERE id=?", (job,)).fetchone()
            if status == "done":
                break
            sleep(.02)
        assert status == "done" and json.loads(result)["status"] == "stale" and sent == []
    finally:
        resume.set()
    with store.connection(write=True) as db:
        db.execute("INSERT INTO members VALUES (?,?,?)", membership)
    assert good(client.get(project))["project"]["head_id"] == route.split("/")[-2]
