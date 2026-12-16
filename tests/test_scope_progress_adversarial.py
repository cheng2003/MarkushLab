"""Independent scope continuation checks on synthetic molecules and temporary databases."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
from itertools import product
from threading import Barrier

from docx import Document
import pytest
from rdkit import Chem

from markush import scope_progress, stage1_scope
from markush.chemistry import import_csv, rebuild
from markush.contracts import Revision
from markush.fragment_split import preview_fragment_split
from markush.stage1_scope import audit_stage1_scope
from markush.work import calculate
from test_stage_01 import project_client, save_rules
from test_stage1_assessments import raw_snapshot
from test_workflow import good, wait_job


def hetero():
    # The independent answer uses fully specified molecules, with no dummy-atom joins.
    base = "Fc1nc({})cc({})c1"
    left, right = ("Br","Cl","I","N"), ("OC","OCC","OC(C)C","OC2CC2")
    rows = dict(zip("ABCD", zip(left,right)))
    data = ("id,SMILES\n" + "".join(f"{key},{base.format(a,b)}\n" for key,(a,b) in rows.items())).encode()
    group = dict(name="G", core=base.format("[*:12]","[*:9]"), assignments={
        k:[a+"[*:12]", "[*:9]"+b] for k,(a,b) in rows.items()})
    full = {Chem.MolToSmiles(Chem.MolFromSmiles(base.format(a,b))) for a,b in product(left,right)}
    return data,group,full


def partial(project_client, monkeypatch):
    client, root = project_client
    data, group, _ = hetero()
    batch = good(client.post(root + "/imports", files={"file":("small.csv",data)}))["batch_id"]
    with monkeypatch.context() as small:
        small.setattr(stage1_scope, "SCOPE_SECONDS", 0)
        revision, outcome = save_rules(client, root, batch, [group])
    assert outcome["draft_scope"]["work_limited"]
    monkeypatch.setattr(scope_progress, "SLICE_LIMIT", 5)
    return client,root,revision,f"{root}/revisions/{revision}"


def token(client,url):
    return {"expected_result_digest":good(client.get(url))["stage1_assessment"]["current"]["result_digest"]}


def advance(client,url):
    return good(client.post(url+"/scope/continue",json=token(client,url)))


@pytest.mark.parametrize("step", [1, 3, 4, 7, 16])
def test_heterocycle_two_claims_including_duplicate_products_without_rebuilding_twice(monkeypatch, step):
    data,group,all_products = hetero()
    rows = import_csv(data)
    rules = Revision(batch_id="local",stage=1,title="cross",groups=[group],
                     claims=[dict(id="main"),dict(id="sub",parent="main")]).model_dump()
    result = calculate(rows,rules,[],lambda _:None)
    expected = all_products - {r["key"] for r in rows}
    assert len(expected) == 12
    memo = scope_progress.Evidence()
    calls = set()
    def rebuild_once(core,parts,**kwargs):
        assert (core,parts) not in calls
        calls.add((core,parts))
        return rebuild(core,parts,**kwargs)
    monkeypatch.setattr(stage1_scope,"rebuild",rebuild_once)
    for _ in range(18):
        before = len(calls)
        scope = audit_stage1_scope(rows,rules,[],limit=step,claim_ranges=result["claim_ranges"],memo=memo)
        assert 0 < len(calls)-before <= step
        if scope["complete"]:
            break
    assert scope["complete"] and scope["checked_combinations"] == 32
    assert set(memo.products.values()) == all_products
    assert len(calls) == 16
    assert scope["extra_count"] == len(expected)
    for claim in scope["claim_checks"]:
        assert claim["extra_digest"] == sha256("\n".join(sorted(expected)).encode()).hexdigest()
        assert claim["candidate_combinations"] == claim["checked_combinations"] == 16


def test_replayed_child_terms_remain_in_the_final_counts():
    core = "Fc1nc([*:1])ccc1"
    assignments = {"A":["Brc1cc(C)ccc1[*:1]"], "B":["Clc1cc(CC)ccc1[*:1]"]}
    group = dict(name="G",core=core,assignments=assignments)
    rules = Revision(batch_id="local",stage=1,title="child",groups=[group]).model_dump()
    definition = preview_fragment_split(rules,assignments["A"][0],"[*:1]c1ccc([*:2])cc1[*:3]",
        group_name="G",replacement_format="smiles",display_mode="independent")["definition"]
    rules["groups"][0]["sub_definitions"] = [definition]
    data = ("id,SMILES\n"+"".join(f"{k},{rebuild(core,v)}\n" for k,v in assignments.items())).encode()
    rows = import_csv(data)
    initial = calculate(rows,rules,[],lambda _:None)
    expected = initial["draft_scope"]
    assert expected["complete"] and expected["child_combinations"] == expected["extra_count"] == 2
    evidence = scope_progress.Evidence()
    for _ in range(10):
        scope = audit_stage1_scope(rows,rules,[],limit=1,memo=evidence,claim_ranges=initial["claim_ranges"])
        if scope["complete"]:
            break
    assert scope["complete"] and scope["extra_count"] == expected["extra_count"]
    assert scope["child_combinations"] == expected["child_combinations"]


def test_versions_approval_word_and_original_job_agree_after_completion(project_client, monkeypatch):
    client,root,revision,url = partial(project_client,monkeypatch)
    original = raw_snapshot(client.app.state.store,revision)
    stale = token(client,url)
    for _ in range(5):
        report = advance(client,url)
        if report["complete"]:
            break
    assert report["complete"] and report["extras"] == 12
    assert good(client.get(url))["job"]["result"]["validation"]["status"] == "expanded"
    assert client.post(url+"/review",json=dict(stale,acknowledge_differences=True)).status_code == 409
    current = token(client,url)
    assert good(client.post(url+"/review",json=dict(current,acknowledge_differences=True)))["ok"]
    assert client.post(url+"/scope/continue",json=current).status_code == 409
    assert token(client,url) == current
    word = client.get(url+"/word")
    assert word.status_code == 200
    text = "\n".join(p.text for p in Document(BytesIO(word.content)).paragraphs)
    assert "16 / 16" in text and "12 个额外结构" in text
    assert "成文范围尚未核完" not in text
    assert raw_snapshot(client.app.state.store,revision) == original
    assert good(client.get(root))["versions"][0]["validation_status"] == "expanded"


def test_same_digest_parallel_requests_commit_only_once(project_client,monkeypatch):
    client,_,revision,url = partial(project_client,monkeypatch)
    old = token(client,url)
    sync = Barrier(2,timeout=10)
    original = scope_progress.advance
    def overlap(*args, **kwargs):
        result = original(*args,**kwargs)
        sync.wait()
        return result
    monkeypatch.setattr(scope_progress,"advance",overlap)
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(lambda _:client.post(url+"/scope/continue",json=old),range(2)))
    assert sorted(r.status_code for r in replies) == [200,409]
    winner = next(r.json() for r in replies if r.status_code==200)
    assert token(client,url)["expected_result_digest"] == winner["result_digest"]
    assert good(client.get(url))["job"]["result"]["draft_scope"]["continuation"] == winner["progress"]


def test_locking_a_row_cannot_claim_to_reuse_evidence_then_restart_from_zero(project_client,monkeypatch):
    client,root,revision,url = partial(project_client,monkeypatch)
    advance(client,url)
    before = advance(client,url)
    assert not before["complete"] and before["progress"]["proofs"] >= 10
    locked = good(client.post(url+"/assignment-decisions",json=dict(action="lock",lines=[2])))
    target = root+"/revisions/"+locked["revision_id"]
    prior = good(client.get(target))["job"]["result"]["draft_scope"].get("continuation")
    result = advance(client,target)
    assert prior and prior["proofs"] == before["progress"]["proofs"]
    assert prior["generation"] != before["progress"]["generation"]
    assert result["progress"]["proofs"] > prior["proofs"]
    assert token(client,url)["expected_result_digest"] == before["result_digest"]
    cleared = good(client.post(target+"/assignment-decisions",json=dict(action="clear",lines=[2])))
    final = advance(client,root+"/revisions/"+cleared["revision_id"])
    assert final["complete"] and final["extras"] == 12 and final["checked"] == 16


def test_non_active_scheme_uses_latest_verified_scope_and_a_fresh_edit_has_no_old_proofs(project_client, monkeypatch):
    client,root,revision,url = partial(project_client,monkeypatch)
    for _ in range(4):
        report = advance(client,url)
    assert report["complete"]
    initial = good(client.get(url))
    assert initial["stage1_schemes"]["active"] == "grouped"
    rules = initial["revision"]["data"]
    rules.update(parent_id=revision, scheme="unique", title="单独的方案")
    changed = good(client.post(root+"/revisions",json=rules))
    wait_job(client,root,changed["job_id"])
    target = good(client.get(root+"/revisions/"+changed["revision_id"]))
    assert target["stage1_schemes"]["active"] == "unique"
    inactive = target["stage1_schemes"]["grouped"]
    assert inactive["revision_id"] == revision and inactive["validation_status"] == "expanded"
    assert "continuation" not in target["job"]["result"]["draft_scope"]
    assert client.post(url+"/scope/continue",json=token(client,url)).status_code == 409


def test_corrupted_evidence_cannot_be_copied_by_a_lock_or_create_a_partial_revision(project_client, monkeypatch):
    client,root,revision,url = partial(project_client,monkeypatch)
    advance(client,url)
    earlier = good(client.get(root))
    with client.app.state.store.connection(write=True) as db:
        db.execute("UPDATE stage1_scope_progress SET evidence=? WHERE revision_id=?", (b"broken",revision))
    locked = client.post(url+"/assignment-decisions",json=dict(action="lock",lines=[2]))
    assert locked.status_code == 409
    latest = good(client.get(root))
    assert latest["project"]["head_id"] == revision
    assert len(latest["versions"]) == len(earlier["versions"])


def test_core_preview_expires_if_only_the_scope_proof_generation_changed(project_client,monkeypatch):
    client, root, revision, url = partial(project_client,monkeypatch)
    old = token(client,url)
    request = {"group":"G","replacement":hetero()[1]["core"].replace(":12]",":21]")}
    preview = good(client.post(url+"/core/preview", json=request))
    assert not preview["strict"].get("blocked_reasons")
    assert client.post(url+"/scope/continue",json=dict(old,proofs=["fake"])).status_code == 422
    report = advance(client,url)
    assert client.post(url+"/scope/continue",json=old).status_code == 409
    commit = client.post(url+"/core/apply", json={"preview_id":preview["preview_id"],"choice":"strict","confirmed":True})
    assert commit.status_code == 409
    assert token(client,url)["expected_result_digest"] == report["result_digest"]
    assert good(client.get(root))["project"]["head_id"] == revision
