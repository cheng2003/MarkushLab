"""December feedback. Only artificial structures and ephemeral projects."""
from copy import deepcopy

import pytest

from markush.joint_values import display_columns, shared_ring
from markush.chemistry import molecule, import_csv, normalize_markush_smiles
from markush.stage1_drawing import catalog
from test_workspace_review import apply, save_first
from test_workspace_v2 import lab, post, upload, wait

CORE = 'NC([*:4])([*:5])C#N'
SERIES = 'ID,SMILES\n001,NC(C)C#N\n002,NC(C)(CC)C#N\n003,NC1(CC1)C#N\n004,NC1(CCC1)C#N\n'


def test_review_closes_rings_once_and_single_swap_is_a_new_revision(lab):
    client, root, _ = lab
    path = save_first(client, root, SERIES, CORE)
    def check(base):
        return client.get(base+"/workspace/variables").json()
    before = check(path)
    assert [len(c['values']) for c in before['variables']] == [2, 2, 2]
    assert before['variables'][0]['values'][0]['kind'] == 'hydrogen'
    for v in before['variables'][2]['values']:
        figure = molecule(v["ring"]["figure"])
        assert figure.GetRingInfo().NumRings() == 1
    assert [list(r["cells"]) for r in before["rows"]][-2:] == [["0/R4+R5"]]*2
    row = before['rows'][0]
    assert row["swaps"] == [[4,5]]
    url = path+'/workspace/assignments/row-preview'
    args = dict(group=row["groups"][0], line=row["line"], operation="swap", pair=[4,5])
    assert client.post(url,json=dict(args, line=4)).status_code == 409
    plan = post(client, url, json=args)
    assert check(path) == before
    new = root+"/revisions/"+apply(client,path,plan)
    after = check(new)
    assert after["variables"][1]["values"][0]["kind"] == "hydrogen"
    assert all(r["rebuilt"] for r in after["rows"])
    restored = post(client,new+'/workspace/assignments/row-preview',json=args)
    back = check(root+"/revisions/"+apply(client,new,restored))
    assert back['variables'] == before['variables']


def test_release_one_exclusion_does_not_reassign_the_other(lab):
    client, root, _ = lab
    batch = upload(client,root,SERIES).json()["batch_id"]
    path = root+"/batches/"+batch+"/drawing"
    task = post(client,path,json=dict(core=CORE,expected_head=None))
    wait(client,root+"/jobs/"+task["job_id"])
    preview = post(client,path+"/preview",json=dict(job_id=task["job_id"],expected_head=None,excluded_ids=["001","002"]))
    saved = post(client,path+"/apply",json=dict(expected_head=None,preview_id=preview["preview_id"],confirmed=True))
    base = root+"/revisions/"+saved["revision_id"]
    row = client.get(base+"/workspace/variables").json()["rows"][0]
    assert row['disposition'] == 'excluded' and row["recoverable"]
    args = dict(group=row["candidate_groups"][0],line=row["line"],operation="excluded")
    preview = post(client,base+"/workspace/assignments/row-preview",json=args)
    new = root+"/revisions/"+apply(client,base,preview)
    rows = client.get(new+"/workspace/variables").json()["rows"]
    assert rows[1]['disposition'] == 'excluded'
    assert rows[0]['rebuilt'] or rows[0]['status'] == "ambiguous"
    assert rows[2]['rebuilt'] and rows[3]['rebuilt']


def test_two_different_atoms_are_never_joint_and_sources_need_both_ports():
    assert shared_ring(molecule("C([*:4])C[*:5]"), "C([*:4])C[*:5]") is None
    term = "C([*:4])C[*:5]"
    entry = dict(ring=shared_ring(molecule(CORE), term), term=term, lines=[2], ids=["001"])
    col = dict(key="0/R4", slot="R4", group="A", values=[entry])
    with pytest.raises(ValueError):
        display_columns([col])
    with pytest.raises(ValueError):
        display_columns([col,deepcopy(col)])


def test_isolated_bridge_does_not_reorder_ports_or_close_distinct_anchors():
    core = normalize_markush_smiles("NC([*:4])([*:5])C1CC[*:13]CC1")
    inputs = ["NC(C)C1CCOCC1", "NC(C)(CC)C1CCOCC1", "NC1(CC1)C2CCOCC2", "NC1(COCC1)C2CCSCC2"]
    records = import_csv(("ID,SMILES\n"+"".join(f"S{i},{s}\n" for i,s in enumerate(inputs))).encode(),
                         retain_unspecified=True)
    args = dict(formula=dict(core=core), records=records, protected=[], history={})
    first = catalog(args)
    assert first["auto"] == catalog(dict(args, records=records[::-1]))["auto"]
    assert len(first["auto"]) == 4 and len(first["rings"]) == 2
    assert "[H][*:4]" in first["auto"]["S0"] and "C[*:4]" in first["auto"]["S1"]
    assert all(any(t.startswith("R13=") for t in parts) for parts in first["auto"].values())
    assert all(ring["slots"] == ["R4","R5"] for ring in first["rings"].values())
    assert "S0" not in catalog(dict(args, protected=["S0"]))["auto"]


def test_fragment_ink_and_native_endpoints_are_independent_of_port_number():
    from io import BytesIO
    from PIL import Image, ImageChops
    from docx import Document
    from markush.chemdraw import EditableFigures, cdxml, cdxml_to_cdx, _verify_drawing
    from markush.export import render_structure_png
    from defusedxml import ElementTree

    widths = []
    for fragment in ("C1CC1[*:12]", "C1CCC(CC1)C2CCCCC2[*:12]", "[13CH3][C@@H](F)[*:12]",
                     "[*:4]/C=C/C[NH2+]C[*:12]", "C(=O)(N[*:12])O"):
        mol = molecule(fragment)
        raw, w, h = render_structure_png(mol, 680, 360, monochrome=True, substituent=True, inline_fragment=True)
        bounds = ImageChops.invert(Image.open(BytesIO(raw)).convert("L")).getbbox()
        assert bounds == (10, 10, w-10, h-10)
        doc = Document()
        writer = EditableFigures()
        writer.draw(doc, mol, 680, 360, 1.45, monochrome=True, substituent=True, paragraph=doc.add_paragraph())
        _, data, inches, height = writer.files[0]
        assert inches == pytest.approx(w/300)
        widths.append(w)
        root = ElementTree.fromstring(data)
        assert len(root.findall(".//curve")) == fragment.count("*")
        assert list(map(float, root.get("BoundingBox").split())) == pytest.approx([0,0,inches*72,height*72],abs=0.006)
        ends = root.findall(".//n[@NodeType='ExternalConnectionPoint']")
        assert len(ends) == fragment.count("*")
        assert all(n.get("Element") == "0" and not n.get("GenericNickname") and not list(n) for n in ends)
        assert b"*" not in data and float(root.get("BondLength")) == pytest.approx(15.84)
        assert b"R12" not in data and b"R12" in cdxml(mol, substituent=True)
        _verify_drawing(cdxml_to_cdx(data), data)
    assert widths[1] > widths[0]
    assert b"R12" in cdxml(molecule("CC[*:12]"))


def test_actual_and_source_word_agree_with_matrix_and_audit(lab):
    from io import BytesIO
    from docx import Document
    from zipfile import ZipFile
    from markush.chemdraw import read_cdx_stream
    client, root, _ = lab
    path = save_first(client, root, SERIES, CORE)+"/workspace/"
    review = client.get(path+"variables").json()
    body = dict(digest=review["digest"],variables=[c["key"] for c in review["variables"]])
    for actual in (True, False):
        result = client.post(path+"variables/word",json=dict(body,actual=actual,editable=True))
        assert result.status_code == 200
        doc = Document(BytesIO(result.content))
        assert len(doc.tables) == (0 if actual else 3)
        with ZipFile(BytesIO(result.content)) as package:
            streams = [read_cdx_stream(package.read(f)) for f in package.namelist() if f.endswith(".bin")]
            # Every observed value has a drawing, including the explicit hydrogen.
            assert len(streams) == sum(len(c["values"]) for c in review["variables"]) == 6
            assert all(b"R4" not in stream and b"R5" not in stream for stream in streams)
    view = client.get(path+"manuscript").json()
    assert [len(c["values"]) for c in view["actual_columns"]] == [2,2,2]
    for keys in (["0/R4"],["0/R4","0/R5"]):
        result = client.post(path+"manuscript/word",json=dict(digest=view["digest"],variables=keys,
                                                               sections=["actual","audit"]))
        assert result.status_code == 200, result.text[:100] if not result.is_success else ""
        doc = Document(BytesIO(result.content))
        assert len([p for p in doc.paragraphs if "共同成环" in p.text and p.text.endswith("共同成环")])==2
        assert "共同成环" in doc.tables[-1].rows[-1].cells[-1].text


def test_undo_recovers_only_the_target_and_does_not_replay_a_lesson(lab):
    from test_stage1_drawing import setup, start, pick, save
    client, root, _ = lab
    _, _, _, path = setup((client, root))
    body, trial = start(client, root, path)
    first = save(client, path, dict(body, selections=[pick(trial, ["A", "B","C"])]))
    body, _ = start(client, root, path, first)
    undone = save(client, path, dict(body, undo_ids=["B"]))
    basis = root+"/revisions/"+undone
    row = client.get(basis+"/workspace/variables").json()["rows"][1]
    assert row["disposition"] == "undo" and row["recoverable"]
    sel = dict(group=row["candidate_groups"][0],line=row["line"],operation="undo")
    plan = post(client,basis+"/workspace/assignments/row-preview",json=sel)
    fresh = root+"/revisions/"+apply(client,basis,plan)
    rows = client.get(fresh+"/workspace/variables").json()["rows"]
    assert rows[1]["status"] == "ambiguous" and rows[0]["rebuilt"] and rows[2]["rebuilt"]
    assert client.post(basis+"/workspace/assignments/row-preview",json=sel).status_code == 409


def test_single_port_blocks_match_global_decomposition(monkeypatch):
    from markush import chem_decomposition as engine
    records=import_csv(("ID,SMILES\n"+"".join(f"{i},{'C'*(1+i%9)}Oc1ccc(F)cc1\n" for i in range(39))
                        +"40,CCN\n41,Oc1ccc(F)cc1\n").encode())
    core="[*:12]Oc1ccc(F)cc1"
    result=engine.decompose(records,core,collect_choices=True)
    monkeypatch.setattr(engine,"_SINGLE_PORT_BLOCK",1000)
    assert result==engine.decompose(records,core,collect_choices=True)
