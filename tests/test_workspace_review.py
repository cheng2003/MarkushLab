"""Synthetic-only V2 supplied formula, cut propagation, trace and selected export tests."""
from io import BytesIO
from zipfile import ZipFile

from docx import Document
import pytest
from rdkit import Chem

from markush.chemdraw import cdxml, cdxml_to_cdx
from markush.chemistry import draft_smiles_molecule, molecule
from markush.workspace_formula import inspect_formula
from test_workspace_v2 import lab, post, upload, wait


SERIES = ("ID,SMILES\n001,CCCOc1ccc(F)cc1\n002,CCCOc1ccc(F)cc1\n003,CCCCOc1ccc(F)cc1\n"
          "004,COc1ccc(F)cc1\n005,CCOc1ccc(Cl)cc1\n006,broken\n")


def save_first(client, root, text=SERIES, core="[*:1]Oc1ccc(F)cc1"):
    batch = upload(client, root, text).json()["batch_id"]
    path = root+"/batches/"+batch+"/drawing"
    trial = post(client, path, json={"core": core, "expected_head": None})
    wait(client, root+"/jobs/"+trial["job_id"])
    preview = post(client, path+"/preview", json={"job_id": trial["job_id"], "expected_head": None})
    saved = post(client, path+"/apply", json={"expected_head": None, "preview_id": preview["preview_id"],
                                             "confirmed": True})
    return root+"/revisions/"+saved["revision_id"]


def apply(client, base, preview):
    return post(client, base+"/changes/apply", json=dict(preview_id=preview["preview_id"], choice="strict",
                                                        confirmed=True))["revision_id"]


@pytest.mark.parametrize("ext", ["cdxml", "cdx", "mol"])
def test_supplied_file_roundtrip_stereo_and_port(ext):
    if ext == "cdx" and not Chem.HasChemDrawCDXSupport():
        pytest.skip("CDX reader not available")
    m = molecule("C[C@@H](F)CC[*:3]")
    data = Chem.MolToMolBlock(m).encode() if ext == "mol" else cdxml(m)
    if ext == "cdx":
        data = cdxml_to_cdx(data)
    packet = inspect_formula("sample."+ext, data)
    assert packet["sites"][0]["label"] == "R3" and packet["stereo"] == 1
    assert Chem.MolToSmiles(molecule(packet["core"])) == Chem.MolToSmiles(m)


def test_supplied_labels_preserved_or_explicitly_rejected(lab):
    client, root, _ = lab
    def inspect(name, raw):
        return client.post("/api/workspace/formula", files={"file": (name, raw)})
    raw = cdxml(draft_smiles_molecule("CC[Ra]"))
    assert inspect("f.cdxml", raw).json()["sites"][0]["label"] == "Ra"
    mapped = inspect("a.smi", "[CH3:42]C[*:1][*:2]").json()
    assert ":42" not in mapped["core"] and len(mapped["sites"]) == 2 and mapped["warnings"]
    assert all(site["linked"] for site in mapped["sites"])
    superscript = inspect("a.smi", "CC([R²])C[Rᵃ]").json()
    assert {s["label"] for s in superscript["sites"]} == {"R2", "Ra"}
    for name, data in [("a.cdxml", b"<CDXML><fragment/><fragment/></CDXML>"),
                       ("a.cdx", b"invalid"), ("a.mol", b"empty"), ("a.smi", b"CC"),
                       ("a.smi", b"CC[*:1][*:1]"), ("a.smi", b"CC[*:1]\nC[*:2]")]:
        assert 400 <= inspect(name, data).status_code < 500
    assert inspect("a.gif", b"x").status_code == 415
    assert inspect("a.mol", b"x" * (1024*1024+1)).status_code == 413
    assert not client.get(root).json()["versions"] and not client.get(root).json()["jobs"]


def test_matrix_retains_every_line_and_consolidates_values(lab):
    client, root, _ = lab
    path = save_first(client, root)+"/workspace/variables"
    report = client.get(path).json()
    assert [r["line"] for r in report["rows"]] == list(range(2, 8))
    assert [r["status"] for r in report["rows"]][-2:] == ["unassigned", "invalid"]
    assert report["rows"][4]["reasons"] and not report["rows"][4]["cells"]
    column, = report["variables"]
    first = column["values"][0]
    assert first["ids"] == ["001", "002"] and first["lines"] == [2, 3]
    assert first["id"] == report["rows"][1]["cells"][column["key"]][0]["id"]
    assert report["rows"][0]["cells"][column["key"]][0]["attachments"]
    assert report == client.get(path).json()


def test_selected_docx_contains_only_real_selected_terms_and_rejects_stale_or_duplicate(lab):
    client, root, _ = lab
    text = "ID,SMILES\n101,COc1ccc(NC)cc1\n102,CCOc1ccc(NCC)cc1\n"
    path = save_first(client, root, text, "[*:1]Oc1ccc(N[*:2])cc1")+"/workspace/variables"
    report = client.get(path).json()
    assert {c["label"] for c in report["variables"]} == {"R1", "R2"}
    choose = dict(digest=report["digest"], variables=["0/R2"])
    response = client.post(path+"/word", json=choose)
    assert response.status_code == 200 and response.headers["X-Markush-Word-Format"] == "images"
    doc = Document(BytesIO(response.content))
    assert len(doc.tables) == 1 and len(doc.inline_shapes) == 2
    assert [row.cells[2].text for row in doc.tables[0].rows[1:]] == ["101", "102"]
    xml = ZipFile(BytesIO(response.content)).read("word/document.xml")
    assert xml.count(b"0/R2#") == 2 and b"0/R1#" not in xml
    for keys in ([], ["0/R3"], ["0/R2", "0/R2"]):
        assert client.post(path+"/word", json={**choose, "variables": keys}).status_code == 422
    assert client.post(path+"/word", json={**choose, "digest": "old"}).status_code == 409


def test_cut_preview_lock_apply_recut_and_restore(lab):
    client, root, _ = lab
    initial = save_first(client, root)
    action = post(client, initial+"/assignment-decisions", json=dict(lines=[3], action="lock"))
    base = root+"/revisions/"+action["revision_id"]
    url = base+"/workspace/cuts"
    request = dict(line=2, slot="R1", group="手绘通式 1")
    options = post(client, url, json=request)["choices"]
    assert len(options) == 2
    target = dict(**request, scope="proximal", bond=options[0]["bond"])
    assert client.post(url+"/preview", json={**target, "bond": 999}).status_code >= 400
    assert client.post(url+"/preview", json={**target, "line": 3}).status_code >= 400
    same = post(client, url+"/preview", json={**target, "scope": "identical"})
    assert [c["id"] for c in same["changes"]] == ["001"]
    post(client, root+"/previews/discard", json={"preview_id": same["preview_id"]})
    preview = post(client, url+"/preview", json=target)
    assert client.get(root).json()["project"]["head_id"] == action["revision_id"]
    assert preview["fork"] and [c["id"] for c in preview["changes"]] == ["001", "003"]
    assert {c["id"] for c in preview["skipped"]} == {"002", "004"}
    assert not preview["strict"]["lost"]
    saved = apply(client, base, preview)
    assert saved == apply(client, base, preview)
    assert client.get(base+"/workspace/variables").status_code == 409
    base = root+"/revisions/"+saved
    packet = client.get(base+"/workspace/variables").json()
    assert packet["rows"][1]["locked"]
    assert list(packet["rows"][1]["cells"]) == ["0/R1"]
    assert len(packet["rows"][0]["cells"]) == 2
    near = packet["variables"][-2]["values"][0]
    assert len(near["order"]) == 2 and "R2" in near["direction"] and "骨架" in near["direction"]
    target.update(group=packet["variables"][-1]["group"], scope="one", bond=options[1]["bond"])
    recut = post(client, base+"/workspace/cuts/preview", json=target)
    assert not recut["fork"] and not recut["strict"]["lost"]
    changed = apply(client, base, recut)
    restored = post(client, root+"/revisions/"+saved+"/restore?expected_head="+changed)
    assert restored["revision_id"] not in [changed, saved]
    wait(client, root+"/jobs/"+restored["job_id"])
    restored_base = root+"/revisions/"+restored["revision_id"]
    assert client.get(restored_base+"/workspace/variables").json()["variables"] == packet["variables"]


def test_rename_is_a_preview_and_keeps_slot_and_link(lab):
    client, root, _ = lab
    base = save_first(client, root)
    url = base+"/workspace/variables/rename"
    target = dict(group="手绘通式 1", slot="R1")
    for bad in ["R2", "R1", "C1-C4", "<bad>"]:
        assert 400 <= client.post(url, json={**target, "label": bad}).status_code < 500
    original = client.get(base+"/workspace/variables").json()
    preview = post(client, url, json={**target, "label": "Ra"})
    assert preview["ids"] == ["001", "002", "003", "004"]
    assert original == client.get(base+"/workspace/variables").json()
    new = apply(client, base, preview)
    after = client.get(root+"/revisions/"+new+"/workspace/variables").json()
    assert after["variables"][0]["label"] == "Ra"
    assert after["variables"][0]["slot"] == "R1"
    assert [r["cells"] for r in original["rows"]] == [r["cells"] for r in after["rows"]]


def test_coverage_retry_keeps_head_and_last_successful_ancestor(lab):
    client, root, _ = lab
    base = save_first(client, root)
    assert client.get(root+"/workspace").json()["last_calculated"] is None
    preview = post(client, base+"/workspace/variables/rename",
                   json=dict(group="手绘通式 1", slot="R1", label="Ra"))
    head = apply(client, base, preview)
    current = root+"/revisions/"+head
    batch = client.get(root).json()["project"]["batch_id"]
    old = next(j for j in client.get(root).json()["jobs"] if j["kind"] == "stage1_draw")
    url = root+"/batches/"+batch+"/drawing/draft"
    assert client.get(url, params={"candidate": old["id"]}).json()["candidate"] is None
    job = client.get(current).json()["job"]
    assert job["target"] == head and job["kind"] == "coverage"
    wait(client, root+"/jobs/"+job["id"])
    with client.app.state.store.connection(write=True) as db:
        db.execute("UPDATE jobs SET status='failed',result=NULL,error='interrupted' WHERE id=?", (job["id"],))
    state = client.get(root+"/workspace").json()
    assert state["last_calculated"] == base.rsplit("/", 1)[1]
    assert state["coverage"]["status"] == "failed"
    assert client.get(base).json()["stage1_draft"]
    retry = post(client, root+"/jobs/"+job["id"]+"/retry")
    assert retry["job_id"] == job["id"]
    wait(client, root+"/jobs/"+job["id"])
    view = client.get(root).json()
    assert view["project"]["head_id"] == head and len(view["versions"]) == 2
    assert client.get(current).json()["stage1_draft"]


def test_fragment_editor_lists_lost_ids_and_respects_locks(lab):
    client, root, _ = lab
    base = save_first(client, root)
    edit = dict(group="手绘通式 1", original="CCC[*:1]", replacement="CC[*:1]", format="smiles")
    before = client.get(root).json()["project"]["head_id"]
    response = client.post(base+"/fragment?confirm_impact=true", json=edit)
    assert response.status_code == 409
    preview = response.json()["detail"]
    assert preview["code"] == "stage1_confirmation_required" and preview["strict"]["lost"] == ["001", "002"]
    assert client.get(root).json()["project"]["head_id"] == before
    action = post(client, base+"/assignment-decisions", json=dict(lines=[3], action="lock"))
    locked = root+"/revisions/"+action["revision_id"]
    response = client.post(locked+"/fragment?confirm_impact=true", json=edit)
    assert response.status_code == 409 and "锁定" in response.text
    assert client.post(base+"/changes/apply", json=dict(choice="strict", confirmed=True,
                                                       preview_id=preview["preview_id"])).status_code == 409


def test_matrix_146_distinct_values(lab):
    client, root, _ = lab
    text = "ID,SMILES\n"+"".join(f"S{i:03d},{'C'*(1+i//13)}C(=O)N{'C'*(1+i%13)}Oc1ccc(F)cc1\n"
                                  for i in range(146))
    url = save_first(client, root, text)+"/workspace/variables"
    report = client.get(url).json()
    assert len(report["rows"]) == len(report["variables"][0]["values"]) == 146
    assert all(r["status"] == "verified" and r["cells"]["0/R1"] for r in report["rows"])
    response = client.post(url+"/word", json={"digest": report["digest"], "variables": ["0/R1"]})
    assert response.status_code == 200
    doc = Document(BytesIO(response.content))
    assert len(doc.inline_shapes) == 146 and len(doc.tables[0].rows) == 147
