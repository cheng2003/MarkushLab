import ctypes
import io
import os
import struct
import tempfile
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from docx import Document
from fastapi.testclient import TestClient
from PIL import Image
from rdkit import Chem

from markush.app import create_app
from markush.chemdraw import (
    CDX_OBJ_BOND,
    CDX_OBJ_CURVE,
    CDX_OBJ_FRAGMENT,
    CDX_OBJ_NODE,
    CDX_OBJ_PAGE,
    CDX_OBJ_TEXT,
    CDX_PROP_2D_POSITION,
    CDX_PROP_ATOM_CHARGE,
    CDX_PROP_ATOM_ENHANCED_STEREO_GROUP,
    CDX_PROP_ATOM_ENHANCED_STEREO_TYPE,
    CDX_PROP_ATOM_GENERIC_NICKNAME,
    CDX_PROP_ATOM_ISOTOPE,
    CDX_PROP_ATOM_NUM_HYDROGENS,
    CDX_PROP_ATOM_RADICAL,
    CDX_PROP_BOND_BEGIN,
    CDX_PROP_BOND_DISPLAY,
    CDX_PROP_BOND_END,
    CDX_PROP_BOND_ORDER,
    CDX_PROP_BOUNDING_BOX,
    CDX_PROP_COLOR_TABLE,
    CDX_PROP_CURVE_POINTS,
    CDX_PROP_FONT_TABLE,
    CDX_PROP_NODE_ELEMENT,
    CDX_PROP_NODE_TYPE,
    CDX_PROP_TEXT,
    CHEMDRAW_OLE_CLSID,
    EditableFigures,
    cdxml,
    cdxml_to_cdx,
    pack_chemdraw_ole,
    verify_word,
    word_available,
)
from tests.support.workflow import HEADERS, PASSWORD, good, login, wait_job


def _parse_cdx_tree(data: bytes):
    # The modern ChemDraw files in the independent pycdxml fixtures start the
    # Document record at byte 22 and place its properties after the object ID.
    assert data[:22] == bytes.fromhex("566a43443031303004030201" + "00" * 10)
    assert struct.unpack_from("<H", data, 22)[0] == 0x8000
    pos = 28

    def read_block():
        nonlocal pos
        props = {}
        children = []
        while pos < len(data):
            tag = struct.unpack_from("<H", data, pos)[0]
            pos += 2
            if tag == 0:
                return props, children
            if tag & 0x8000:
                obj_id = struct.unpack_from("<I", data, pos)[0]
                pos += 4
                c_props, c_children = read_block()
                children.append((tag, obj_id, c_props, c_children))
            else:
                length = struct.unpack_from("<H", data, pos)[0]
                pos += 2
                if length == 0xFFFF:
                    length = struct.unpack_from("<I", data, pos)[0]
                    pos += 4
                props[tag] = data[pos:pos + length]
                pos += length
        raise AssertionError("Unexpected EOF before kCDXTag_EndObject")

    root_props, root_children = read_block()
    assert data[pos:] == b"\x00\x00"
    return root_props, root_children


def test_cdxml_to_cdx_preserves_atoms_bonds_wavy_cuts_and_labels():
    core = Chem.MolFromSmiles("c1[cH:1]c([*:2])cc(N(=O)=O)c1[C@@H](F)Cl")
    core_cdx = cdxml_to_cdx(cdxml(core, x_sites=1, substituent=False, legend="式（I-1）"))
    root_props, pages = _parse_cdx_tree(core_cdx)
    assert CDX_PROP_FONT_TABLE in root_props
    assert CDX_PROP_COLOR_TABLE in root_props
    assert CDX_PROP_BOUNDING_BOX in root_props
    assert len(pages) == 1 and pages[0][0] == CDX_OBJ_PAGE

    _, _, page_props, page_children = pages[0]
    assert CDX_PROP_BOUNDING_BOX in page_props
    fragments = [c for c in page_children if c[0] == CDX_OBJ_FRAGMENT]
    texts = [c for c in page_children if c[0] == CDX_OBJ_TEXT]
    assert len(fragments) == 1
    assert len(texts) == 1

    decoded_labels = []
    for _, _, t_props, _ in texts:
        assert CDX_PROP_2D_POSITION in t_props
        raw = t_props[CDX_PROP_TEXT]
        run_count = struct.unpack_from("<H", raw, 0)[0]
        assert run_count == 1
        decoded_labels.append(raw[2 + 10 * run_count:].decode("utf-8"))
    assert decoded_labels == ["式（I-1）"]

    nodes = [c for c in fragments[0][3] if c[0] == CDX_OBJ_NODE]
    bonds = [c for c in fragments[0][3] if c[0] == CDX_OBJ_BOND]
    elements = {struct.unpack("<h", n[2][CDX_PROP_NODE_ELEMENT])[0] for n in nodes if CDX_PROP_NODE_ELEMENT in n[2]}
    charges = {struct.unpack("<b", n[2][CDX_PROP_ATOM_CHARGE])[0] for n in nodes if CDX_PROP_ATOM_CHARGE in n[2]}
    assert elements == {0, 7, 8, 9, 17}
    assert charges == {-1, 1}
    assert any(struct.unpack("<h", b[2][CDX_PROP_BOND_DISPLAY])[0] == 3 for b in bonds if CDX_PROP_BOND_DISPLAY in b[2])
    for index, name, degree in ((1, b"X1", 2), (3, b"R2", 1)):
        _, node, props, children = nodes[index]
        assert props[CDX_PROP_NODE_TYPE] == b"\x07\x00"
        assert props[CDX_PROP_ATOM_GENERIC_NICKNAME] == b"\x00\x00" + name
        assert props[CDX_PROP_NODE_ELEMENT] == b"\x00\x00"
        assert children[0][2][CDX_PROP_TEXT].endswith(name)
        endpoint = struct.pack("<I", node)
        assert sum(endpoint in (b[2][CDX_PROP_BOND_BEGIN], b[2][CDX_PROP_BOND_END]) for b in bonds) == degree

    sub = Chem.MolFromSmiles("CC(=O)N[*:1]")
    sub_xml = cdxml(sub, substituent=True)
    sub_cdx = cdxml_to_cdx(sub_xml)
    _, sub_pages = _parse_cdx_tree(sub_cdx)
    sub_frags = [c for c in sub_pages[0][3] if c[0] == CDX_OBJ_FRAGMENT]
    assert len(sub_frags) == 1
    assert sum(item[0] == CDX_OBJ_BOND for item in sub_frags[0][3]) == sub.GetNumBonds()
    cut, = [item for item in sub_pages[0][3] if item[0] == CDX_OBJ_CURVE]
    assert len(cut[2][CDX_PROP_CURVE_POINTS]) == 2 + 15 * 8
    reloaded, = Chem.MolsFromCDXML(sub_xml.decode())
    assert Chem.MolToSmiles(reloaded) == Chem.MolToSmiles(sub)

    triple_iso = Chem.MolFromSmiles("C#C[13CH2][C](C)C")
    ti_cdx = cdxml_to_cdx(cdxml(triple_iso))
    _, ti_pages = _parse_cdx_tree(ti_cdx)
    ti_frag = ti_pages[0][3][0][3]
    ti_nodes = [c for c in ti_frag if c[0] == CDX_OBJ_NODE]
    ti_bonds = [c for c in ti_frag if c[0] == CDX_OBJ_BOND]
    assert any(struct.unpack("<h", b[2][CDX_PROP_BOND_ORDER])[0] == 0x0004 for b in ti_bonds if CDX_PROP_BOND_ORDER in b[2])
    assert any(struct.unpack("<h", n[2][CDX_PROP_ATOM_ISOTOPE])[0] == 13 for n in ti_nodes if CDX_PROP_ATOM_ISOTOPE in n[2])
    assert any(struct.unpack("<B", n[2][CDX_PROP_ATOM_RADICAL])[0] == 1 for n in ti_nodes if CDX_PROP_ATOM_RADICAL in n[2])
    assert any(CDX_PROP_ATOM_NUM_HYDROGENS in n[2] for n in ti_nodes)
    assert all(CDX_PROP_BOND_BEGIN in b[2] and CDX_PROP_BOND_END in b[2] for b in ti_bonds)


def test_cdxml_round_trip_keeps_distinct_connected_variable_nodes():
    mol = Chem.MolFromSmiles("c1ccccc1[*:3][*:6][*:7]")
    mol.GetAtomWithIdx(7).SetProp("atomLabel", "R3a")
    mol.GetAtomWithIdx(8).SetProp("atomLabel", "R3b")
    reloaded, = Chem.MolsFromCDXML(cdxml(mol).decode())
    variables = {atom.GetProp("atomLabel"): atom for atom in reloaded.GetAtoms() if atom.GetAtomicNum() == 0}
    assert set(variables) == {"R3", "R3a", "R3b"}
    assert {a.GetAtomicNum() for a in variables["R3"].GetNeighbors()} == {0, 6}
    assert {a.GetProp("atomLabel") for a in variables["R3a"].GetNeighbors()} == {"R3", "R3b"}
    assert variables["R3b"].GetDegree() == 1


def test_cdx_keeps_enhanced_stereo_type_and_group():
    base = "F[C@H](Cl)[C@H](Br)I"
    outputs = set()
    for suffix, stereo_code, group_code in (("|&1:1,3|", 4, b"\x01\x00"),
                                            ("|o1:1,3|", 3, b"\x01\x00"),
                                            ("|a:1,3|", 2, None)):
        payload = cdxml_to_cdx(cdxml(Chem.MolFromSmiles(f"{base} {suffix}")))
        outputs.add(payload)
        _, pages = _parse_cdx_tree(payload)
        nodes = [item for item in pages[0][3][0][3] if item[0] == CDX_OBJ_NODE]
        stereo = [(props[CDX_PROP_ATOM_ENHANCED_STEREO_TYPE], props.get(CDX_PROP_ATOM_ENHANCED_STEREO_GROUP))
                  for _, _, props, _ in nodes if CDX_PROP_ATOM_ENHANCED_STEREO_TYPE in props]
        assert stereo == [(bytes([stereo_code]), group_code)] * 2
    assert len(outputs) == 3


def test_pack_chemdraw_ole_small_and_large_cfbf():
    small_cdx = cdxml_to_cdx(cdxml(Chem.MolFromSmiles("c1ccccc1")))
    large_cdx = cdxml_to_cdx(cdxml(Chem.MolFromSmiles("C" * 180 + "NO")))
    assert len(small_cdx) < 4096
    assert len(large_cdx) >= 4096

    for payload in (small_cdx, large_cdx):
        ole_bytes = pack_chemdraw_ole(payload)
        assert ole_bytes.startswith(b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1")
        assert len(ole_bytes) % 512 == 0
        assert payload in ole_bytes
        assert CHEMDRAW_OLE_CLSID in ole_bytes
        assert b"ChemDraw.Document.6.0\x00" in ole_bytes

        if os.name == "nt":
            ole32 = ctypes.windll.ole32
            with tempfile.TemporaryDirectory() as td:
                path = Path(td) / "obj.bin"
                path.write_bytes(ole_bytes)
                stg = ctypes.c_void_p()
                assert ole32.StgOpenStorage(str(path), None, 0x20, None, 0, ctypes.byref(stg)) == 0
                try:
                    cf = ctypes.c_uint16(0)
                    user_type = ctypes.c_wchar_p()
                    assert ole32.ReadFmtUserTypeStg(stg, ctypes.byref(cf), ctypes.byref(user_type)) == 0
                    assert user_type.value == "CS ChemDraw Drawing"
                    ole32.CoTaskMemFree(user_type)
                finally:
                    vtbl = ctypes.cast(stg, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
                    ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl[2])(stg)


def test_editable_figures_pure_python_end_to_end_word_export(tmp_path, monkeypatch):
    assert word_available() is True
    app = create_app(tmp_path)
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("editor", PASSWORD)
        login(client, "editor")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "Pure ChemDraw Export"}))["id"]
        csv_body = "\n".join([
            "no.,SMILES",
            "1,Cc1ncc(NC2CCN(S(=O)(=O)c3ccccc3)CC2)cc1",
            "2,CCc1ncc(NC2CCN(S(=O)(=O)c3ccc(F)cc3)CC2)cc1",
        ])
        batch = good(client.post(
            f"{project}/imports",
            files={"file": ("chem.csv", csv_body.encode("utf-8"), "text/csv")},
        ))["batch_id"]
        dec = good(client.post(
            f"{project}/batches/{batch}/decompose",
            json={"core": "[*:1]c1ncc([*:2])cc1"},
        ))
        groups = wait_job(client, project, dec["job_id"])["groups"]
        saved = good(client.post(
            f"{project}/revisions",
            json={
                "batch_id": batch,
                "stage": 1,
                "title": "纯Python可编辑导出测试",
                "scope": "finite",
                "groups": groups,
            },
        ))
        assert wait_job(client, project, saved["job_id"])["exact"]
        rev = saved["revision_id"]

        plain_resp = client.get(f"{project}/revisions/{rev}/word")
        assert plain_resp.status_code == 200
        plain_doc = Document(io.BytesIO(plain_resp.content))
        expected_count = len(plain_doc.inline_shapes)
        assert expected_count >= 2

        download_url = f"{project}/revisions/{rev}/word?chemdraw=true&image_fallback=true"
        cd_resp = client.get(download_url)
        assert cd_resp.status_code == 200, cd_resp.text
        assert cd_resp.headers["X-Markush-Word-Format"] == "chemdraw"
        assert cd_resp.headers["Content-Disposition"] == plain_resp.headers["Content-Disposition"]
        verify_word(cd_resp.content, expected_count)

        def fail_embedding(*args):
            raise ValueError("CDX conversion fixture failure")

        monkeypatch.setattr(EditableFigures, "embed", fail_embedding)
        fallback = client.get(download_url)
        assert fallback.is_success
        assert fallback.headers["X-Markush-Word-Format"] == "images"
        assert fallback.headers["Content-Disposition"] == cd_resp.headers["Content-Disposition"]
        fallback_doc = Document(io.BytesIO(fallback.content))
        assert len(fallback_doc.inline_shapes) == expected_count
        assert [p.text for p in fallback_doc.paragraphs] == [p.text for p in plain_doc.paragraphs]
        assert client.get(f"{project}/revisions/{rev}/word?chemdraw=true").status_code == 409

        # Ensure python-docx can open the resulting document and all preview images are valid PNGs.
        reloaded = Document(io.BytesIO(cd_resp.content))
        assert len(reloaded.paragraphs) == len(plain_doc.paragraphs)
        assert not {"结构核对记录", "输入编号与结构", "限定组与输入编号", "取代基连接位置对照"}.intersection(
            paragraph.text for paragraph in reloaded.paragraphs
        )
        with ZipFile(io.BytesIO(cd_resp.content)) as zf:
            rels = ET.fromstring(zf.read("word/_rels/document.xml.rels"))
            img_targets = [
                rel.get("Target")
                for rel in rels
                if rel.get("Type", "").endswith("/image") and "chemdrawPreview" in rel.get("Target", "")
            ]
            assert len(img_targets) == expected_count
            for target in img_targets:
                with Image.open(io.BytesIO(zf.read("word/" + target))) as im:
                    assert im.format == "PNG" and im.width > 0 and im.height > 0
