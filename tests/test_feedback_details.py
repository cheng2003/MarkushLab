"""Only artificial inputs. Verify the saved audit, not just the preview."""
from io import BytesIO
from zipfile import ZipFile

from docx import Document
import pytest
from rdkit import Chem

from markush.chem_rebuild import rebuild
from markush.chemdraw import EditableFigures, cdxml_to_cdx, read_cdx_stream
from markush.export import add_structure_image
from test_complex_closures import trial
from test_feedback_1222 import CORE, SERIES
from test_feedback_followup import make_rows, append_drawing
from test_workspace_review import apply, save_first
from test_workspace_v2 import lab, upload, post, wait


def document(response):
    assert response.status_code == 200, response.content[:120]
    doc = Document(BytesIO(response.content))
    return "\n".join(p.text for p in doc.paragraphs), doc.tables


def test_stereo_filter_batch_audit_stale_exports_and_peer(lab):
    client, root, password = lab
    records = ["CC(Br)C#N", "C[C@H](Br)C#N", "C[C@@H](Br)C#N", "CC(F)C#N", "CC(O)C#N", "CCC(C)CO"]
    base = save_first(client, root, make_rows(records), "CC([*:12])C#N")
    path = base+"/workspace/variables"
    manuscript = base+"/workspace/manuscript"
    before = client.get(path).json()
    old = client.get(manuscript).json()
    assert before["counts"]["review"] == 3
    toggle = dict(generation=0, skip=True)
    changed = client.put(path+"/stereo", json=toggle)
    assert changed.status_code == 200
    new = changed.json()
    assert sum(new["counts"].values()) == 6
    assert [r["status"] for r in new["rows"]] == ["skipped", "verified", "verified", "skipped", "skipped", "unassigned"]
    assert new["counts"]["skipped"] == 3 and new["counts"]["verified"] == 2
    assert not any(v["pending"] for c in new["variables"] for v in c["values"])
    assert client.put(path+"/stereo",json=toggle).status_code == 409
    assert client.post(base+"/review",json=dict(stereo_generation=0, acknowledge_differences=True)).status_code == 409
    keys = [c["key"] for c in new["variables"]]
    assert client.post(path+"/word",json=dict(digest=before["digest"],variables=keys)).status_code == 409
    assert client.post(manuscript+"/word",json=dict(digest=old["digest"],variables=keys,sections=["audit"])).status_code == 409
    assert client.put(root+"/members",json=dict(username="peer",role="editor")).is_success
    post(client,"/api/login",json=dict(username="peer",password=password))
    assert client.get(path).json() == new
    for editable in (False, True):
        for actual in (False, True):
            args = dict(digest=new["digest"], variables=keys, actual=actual, editable=editable)
            text, tables = document(client.post(path+"/word", json=args))
            assert "整批待核对 1 条" in text and "已跳过构型提醒 3 条" in text
            assert "001、004、005" in text
            assert not any("待核对" in cell.text for t in tables for row in t.rows for cell in row.cells)
    view = client.get(manuscript).json()
    assert view["check"]["pending"] == 1 and view["check"]["skipped"] == 3
    text, tables = document(client.post(manuscript+"/word",json=dict(digest=view["digest"],variables=keys,sections=["audit"])))
    assert "输入待核对 1 条" in text and "已跳过构型提醒 3 条" in text
    assert "已跳过构型提醒" in tables[-1].rows[1].cells[2].text
    assert "未匹配" in tables[-1].rows[-1].cells[2].text
    restored = client.put(path+"/stereo",json=dict(generation=1,skip=False)).json()
    assert before["rows"] == restored["rows"] and before["counts"] == restored["counts"]


def test_hydrogen_is_first_without_assigning_or_inverting_a_stereocenter(lab):
    values = ["N[C@H](C)C#N", "N[C@@H](C)C#N", "N[C@H](CC)C#N", "N[C@@H](CC)C#N"]
    for core in (CORE, "N#CC([*:5])([*:4])N"):
        auto = trial(core,values)["auto"]
        assert len(auto) == len(values)
        for key, parts in auto.items():
            assert "[H][*:4]" in parts
            expected = Chem.MolToSmiles(Chem.MolFromSmiles(values[int(key)-1]))
            proof = {}
            assert rebuild(core,parts,input_key=expected,evidence=proof) == expected
            assert proof["centers"]
    client, root, _ = lab
    base = save_first(client, root, make_rows(values), CORE)
    before = client.get(base+"/workspace/variables").json()
    centers = [r["input_centers"] for r in before["rows"]]
    assert centers[0] != centers[1] and centers[2] != centers[3]
    row = before["rows"][0]
    change = dict(line=row["line"],group=row["groups"][0],operation="swap",pair=[4,5])
    preview = post(client, base+"/workspace/assignments/row-preview", json=change)
    current = root+"/revisions/"+apply(client,base,preview)
    after = client.get(current+"/workspace/variables").json()
    assert [r["input_centers"] for r in after["rows"]] == centers
    assert after["rows"][0]["restores"] == [[4,5]]
    assert all(r["rebuilt"] for r in after["rows"])
    text, _ = document(client.post(current+"/workspace/variables/word",
                       json=dict(digest=after["digest"],variables=["0/R4","0/R5"],actual=True,editable=True)))
    assert all(r["id"]+" · "+r["input_centers"] in text for r in after["rows"])


def test_removed_formula_does_not_hide_or_overwrite_old_exclusion(lab):
    client, root, _ = lab
    batch = upload(client,root,SERIES+"005,COc1ccc(F)cc1\n006,CCOc1ccc(F)cc1\n007,CCCOc1ccc(F)cc1\n").json()["batch_id"]
    first = append_drawing(client,root,batch,CORE)
    path = root+"/batches/"+batch+"/drawing"
    job = post(client,path,json=dict(core="[*:1]Oc1ccc(F)cc1",expected_head=first))["job_id"]
    wait(client,root+"/jobs/"+job)
    preview = post(client,path+"/preview",json=dict(job_id=job,expected_head=first,excluded_ids=["005"]))
    saved = post(client,path+"/apply",json=dict(expected_head=first,preview_id=preview["preview_id"],confirmed=True))
    base = root+"/revisions/"+saved["revision_id"]
    before = client.get(base+"/workspace/variables").json()
    assert before["rows"][4]["recoverable"]
    plan = post(client,base+"/workspace/variables/organize",json=dict(group=before["diagrams"][0]["name"],only=True))
    after = root+"/revisions/"+apply(client,base,plan)
    row = client.get(after+"/workspace/variables").json()["rows"][4]
    assert row["status"] == "unassigned" and not row["groups"] and "重新匹配" in "".join(row["reasons"])
    args = dict(line=row["line"],group=before["diagrams"][0]["name"],operation="excluded")
    assert client.post(after+"/workspace/assignments/row-preview",json=args).status_code == 409


def test_long_fragment_scales_once_without_losing_the_cut_or_atoms():
    mol = Chem.MolFromSmiles("C"*44+"[*:14]")
    doc = Document()
    add_structure_image(doc,mol,640,360,1.8,substituent=True,paragraph=doc.add_paragraph())
    assert doc.inline_shapes[0].width.inches == pytest.approx(5.45)
    writer = EditableFigures()
    doc = Document()
    writer.draw(doc,mol,640,360,1.8,substituent=True,paragraph=doc.add_paragraph())
    _, xml, width, height = writer.files[0]
    assert width == pytest.approx(5.45) and height > 0
    assert b"*" not in xml and b"R14" not in xml and b"ExternalConnectionPoint" in xml
    data = BytesIO()
    doc.save(data)
    with ZipFile(BytesIO(writer.embed(data.getvalue()))) as archive:
        item, = [f for f in archive.namelist() if f.endswith(".bin")]
        stream = read_cdx_stream(archive.read(item))
        assert stream == cdxml_to_cdx(xml)
    params = Chem.CDXMLParserParams()
    params.format = Chem.CDXMLFormat.CDX
    native, = Chem.MolsFromCDXML(stream,params)
    assert native.GetNumAtoms() == 45 and native.GetNumBonds() == 44
    assert sum(not a.GetAtomicNum() for a in native.GetAtoms()) == 1


def test_redraw_after_other_formula_assigns_new_siblings_and_preserves_coverage(lab):
    client, root, _ = lab
    values = ["COc1ccc(F)cc1", "NC(C)C#N", "NC(CC)(C)C#N", "NC1(COCC1)C#N",
              "N[C@H](C)C#N", "N[C@](C)(CC)C#N", "N[C@@](C)(CC)C#N"]
    batch = upload(client, root, make_rows(values)).json()["batch_id"]
    first = append_drawing(client, root, batch, "[*:1]Oc1ccc(F)cc1")
    second = append_drawing(client, root, batch, CORE, first)
    base = root + "/revisions/" + second
    view = client.get(base + "/workspace/variables").json()
    assert all(r["rebuilt"] for r in view["rows"])
    assert not view["counts"]["ambiguous"]
    a, b = view["rows"][-2:]
    assert a["input_centers"] != b["input_centers"]
    assert a["swaps"] == b["swaps"] == [[4, 5]]
    change = dict(line=a["line"], group=a["groups"][0], operation="swap", pair=[4, 5])
    plan = post(client, base + "/workspace/assignments/row-preview", json=change)
    saved = root + "/revisions/" + apply(client, base, plan)
    rows = client.get(saved + "/workspace/variables").json()["rows"]
    assert rows[-2]["restores"] == [[4, 5]]
    assert [r.get("input_centers") for r in rows] == [r.get("input_centers") for r in view["rows"]]
    assert all(r["rebuilt"] for r in rows)


def test_partial_previous_drawing_preserves_existing_order_and_fills_new_rows():
    results = trial(CORE, ["NC(C)C#N", "NC(CC)(C)C#N", "NC1(COCC1)C#N"],
                    expected_head="old", matching_assignments={"001": ["C[*:4]", "[H][*:5]"]})
    assert results["auto_ids"] == ["001", "002", "003"]
    assert "C[*:4]" in results["auto"]["001"]
    assert "C[*:4]" in results["auto"]["002"]
    assert not results["families"]
