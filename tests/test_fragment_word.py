"""Stage 8: trace selected cuts to input rows and to the actual parts in Word."""
from collections import Counter
from copy import deepcopy
from io import BytesIO
from zipfile import ZipFile

import pytest
from docx import Document
from lxml import etree
from rdkit import Chem

from markush.chemdraw import read_cdx_stream
from test_fragment_choices_api import start, choose, commit
from test_workspace_v2 import lab, post


def mixed(lab):
    client, root, path, draw = start(lab)
    request, trial, menu = draw(None)
    fragment, = menu["fragments"]
    exception = choose(trial, fragment, 1, ["012"])["selections"]
    first = post(client, path+"/preview", json=dict(request, selections=exception, lock=True))
    head = commit(client, path, None, first)
    request, trial, menu = draw(head)
    fragment, = menu["fragments"]
    second = post(client, path+"/preview", json=dict(request, **choose(trial, fragment, 2)))
    return client, root+"/revisions/"+commit(client, path, head, second)


def objects(data):
    params = Chem.CDXMLParserParams()
    params.format = Chem.CDXMLFormat.CDX
    with ZipFile(BytesIO(data)) as doc:
        rels = {r.get("Id"): r.get("Target") for r in etree.fromstring(doc.read("word/_rels/document.xml.rels"))}
        root = etree.fromstring(doc.read("word/document.xml"))
        lookup = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
        result = {}
        for obj in root.xpath('//*[local-name()="object"]'):
            tag = obj.xpath('./*[local-name()="shape"]')[0].get("alt", "")
            rid = obj.xpath('./*[local-name()="OLEObject"]')[0].get(lookup)
            if tag.startswith("fragment/"):
                mol, = Chem.MolsFromCDXML(read_cdx_stream(doc.read("word/"+rels[rid])), params)
                assert tag not in result
                result[tag] = Chem.MolToSmiles(mol)
        return result, "".join(root.xpath('//*[local-name()="t"]/text()'))


def test_same_whole_two_cuts_from_locked_source_across_every_export(lab):
    client, base = mixed(lab)
    result = []
    for endpoint in ["variables", "manuscript"]:
        url = base+"/workspace/"+endpoint
        view = client.get(url).json()
        item, = view["fragment_sets"]
        result.append(item)
        assert item["structure"] == "OCC[*:1]" and item["keys"] == ["0/R1", "0/R2"]
        common, separate = item["plans"]
        assert [s["id"] for s in common["sources"]] == [f"{n:03}" for n in range(1, 12)]
        assert [s["id"] for s in separate["sources"]] == ["012"]
        assert separate["sources"][0]["locked"]
        for plan, n in [(common, 2), (separate, 1)]:
            assert [p["site"] for p in plan["segments"]] == ["R1","R2"]
            for s in plan["sources"]:
                assert s["bonds"] == [n+3]
                assert s["atoms"] == [list(range(4, 4+n)), list(range(4+n, 7))]
        modes = [dict(actual=True),dict(actual=False)] if endpoint == "variables" else [
            dict(sections=["definition","figures"]),dict(sections=["actual","audit"]),dict(sections=["audit"])]
        for options in modes:
            body = dict(digest=view["digest"], variables=item["keys"], editable=True, **options)
            response = client.post(url+"/word", json=body)
            assert response.status_code == 200, response.text[:200]
            assert response.headers["X-Markush-Word-Format"] == "chemdraw"
            drawn, text = objects(response.content)
            assert Counter(drawn.values()) == Counter(["*CCO","*CC*","*O","*C*","*CO"])
            assert "完整片段与实际切口" in text and "11 次" in text and "锁定 012" in text
            assert "001、002、003、004、005、006、007、008、009、010、011" in text
            paragraphs = Document(BytesIO(response.content)).paragraphs
            start_index = next(i for i, p in enumerate(paragraphs) if p.text == "完整片段与实际切口")
            end_index = max(i for i, p in enumerate(paragraphs) if p.text.startswith("R2　"))
            assert end_index > start_index
            assert all(p.paragraph_format.keep_with_next for p in paragraphs[start_index:end_index])
            assert not paragraphs[end_index].paragraph_format.keep_with_next
    assert result[0] == result[1]
    for editable in (True, False):
        response = client.get(base+"/word", params={"chemdraw": editable, "system_only": True})
        assert response.status_code == 200, response.text[:200]
        drawn, text = objects(response.content)
        assert "完整片段与实际切口" in text and "锁定 012" in text
        assert len(drawn) == (5 if editable else 0)


def test_missing_duplicate_or_swapped_fragment_sources_cannot_export(lab):
    from markush.workspace_review import variable_word, Selection
    client, base = mixed(lab)
    data = client.get(base+"/workspace/variables").json()
    body = Selection(digest=data["digest"],variables=["0/R1"])
    for action in ("drop","duplicate","swap","site","bond","whole"):
        view = deepcopy(data)
        item, = view["fragment_sets"]
        a, b = item["plans"]
        if action == "drop":
            a["sources"].pop()
        elif action == "duplicate":
            a["sources"][0] = a["sources"][1]
        elif action == "swap":
            a["sources"][0], b["sources"][0] = b["sources"][0], a["sources"][0]
        elif action == "site":
            a["segments"][0]["site"] = "R2"
        elif action == "bond":
            b["sources"][0]["bonds"] = [5]
        else:
            item["structure"] = "NCC[*:1]"
        with pytest.raises(ValueError, match="片段"):
            variable_word(view,body)


def test_embedding_rejects_valid_but_unrelated_cdx_even_with_fallback(monkeypatch):
    from markush import chemdraw
    from markush.chemistry import molecule
    from markush.word_delivery import render_word
    from fastapi import HTTPException
    def word(*, draw=None):
        assert draw is not None, "a chemical mismatch must not become an image"
        doc = Document()
        draw(doc,molecule("OC[*:1]"),640,360,1.8,substituent=True,paragraph=doc.add_paragraph())
        buf = BytesIO()
        doc.save(buf)
        return buf.getvalue()
    original = chemdraw.cdxml
    def wrong(mol, **kwargs):
        return original(molecule("NC[*:1]"), **kwargs)
    monkeypatch.setattr(chemdraw, "cdxml", wrong)
    with pytest.raises(HTTPException) as failure:
        render_word(word,chemdraw=True,image_fallback=True,available=lambda:True,figure_factory=chemdraw.EditableFigures)
    assert failure.value.status_code == 409



@pytest.mark.parametrize("expected,other", [
    ("O=C([*:2])C[*:1]", "O=C([*:1])C[*:2]"),
    ("F[C@H](Cl)[*:1]", "F[C@@H](Cl)[*:1]"),
    ("F/C=C/[*:1]", "F/C=C\\[*:1]"),
    ("C=[*:1]", "C#[*:1]"),
    ("[H][*:1]", "[2H][*:1]"),
    ("[*:1][*:2]", "[*:1]=[*:2]"),
    ("C1C([*:2])OCC1[*:1]", "CC([*:2])OCC[*:1]"),
    ("C[C@@]([*:1])(F)[*:2]", "C[C@]([*:1])(F)[*:2]"),
    ("[*:1]C(F)([*:2])[*:3]", "[*:1]C(Cl)([*:2])[*:3]"),
])
def test_real_cdx_preserves_port_order_stereo_ring_and_bonds(expected, other):
    from markush.chemdraw import cdxml, cdxml_to_cdx
    from markush.cdx_audit import read_fragment, DrawingIntegrityError
    from markush.chemistry import molecule

    def draw(smiles):
        return cdxml_to_cdx(cdxml(molecule(smiles), substituent=True, anonymous_cuts=True))

    original = molecule(expected)
    assert Chem.MolToSmiles(read_fragment(draw(expected), original)) == Chem.MolToSmiles(original)
    with pytest.raises(DrawingIntegrityError):
        read_fragment(draw(other), original)


@pytest.mark.parametrize("length,second", [(0, "fragment"), (1, "hydrogen")])
def test_short_chain_has_three_actual_drawings_even_with_an_empty_atom_set(lab, length, second):
    from test_workspace_v2 import upload, wait
    client, root, _ = lab
    batch = upload(client, root, "ID,SMILES\n001,FC\n").json()["batch_id"]
    path = root + "/batches/" + batch + "/drawing"
    job = post(client, path, json=dict(core="F[*:1][*:2]", expected_head=None))["job_id"]
    trial = wait(client, root+"/jobs/"+job)
    request = dict(job_id=job, expected_head=None)
    fragment, = post(client, path+"/fragment-choices", json=request)["fragments"]
    preview = post(client, path+"/preview", json=dict(request, **choose(trial, fragment, length)))
    url = root+"/revisions/"+commit(client, path, None, preview)+"/workspace/variables"
    data = client.get(url).json()
    item, = data["fragment_sets"]
    plan, = item["plans"]
    assert plan["sources"][0]["atoms"] == ([[1], []] if length else [[], [1]])
    assert plan["segments"][1]["kind"] == second
    result = client.post(url+"/word", json=dict(digest=data["digest"], variables=["0/R1"], editable=True))
    assert result.status_code == 200, result.text[:200]
    drawings, _ = objects(result.content)
    assert len(drawings) == 3
    assert list(drawings.values())[0] == "*C"
    assert ("*[H]" in drawings.values()) if length else ("**" in drawings.values())


def test_selection_does_not_leak_unrelated_sites_or_invent_missing_mappings(lab, monkeypatch):
    from markush import workspace_fragments
    client, base = mixed(lab)
    url = base+"/workspace/variables"
    view = client.get(url).json()
    request = dict(digest=view["digest"], variables=["0/R3"], editable=True)
    reply = client.post(url+"/word", json=request)
    assert reply.status_code == 200, reply.text[:200]
    assert objects(reply.content)[0] == {}
    original = workspace_fragments._mapped_source
    monkeypatch.setattr(workspace_fragments, "_mapped_source",
                        lambda f, s, r: r["id"] != "012" and original(f, s, r))
    new = client.get(url).json()
    assert [s["id"] for s in new["fragment_pending"][0]["sources"]] == ["012"]
    assert len(new["fragment_sets"][0]["plans"]) == 1
    assert new["rows"][-1]["status"] == "review" and new["counts"]["verified"] == 11
    assert new["rows"][-1]["fragment_review_only"] and new["rows"][-1]["locked"]
    assert new["diagrams"][0]["confirmed"] == 11
    request.update(variables=["0/R1"])
    assert client.post(url+"/word", json=request).status_code == 409
    request.update(digest=new["digest"])
    reply = client.post(url+"/word", json=request)
    assert reply.status_code == 200, reply.text[:200]
    drawings, text = objects(reply.content)
    assert len(drawings) == 3 and "完整片段或切口待核对" in text and "编号 012。保留已知取值" in text


def test_combined_audit_and_actual_never_duplicate_joint_figures(lab):
    from review_examples import series, table
    from test_workspace_review import save_first
    client, root, _ = lab
    core, inputs = series("adjacent")
    url = save_first(client, root, table(inputs[:3]), core)+"/workspace/manuscript"
    view = client.get(url).json()
    assert not view["fragment_sets"]
    result = client.post(url+"/word", json=dict(digest=view["digest"], sections=["actual","audit"],
                                                variables=["0/R6"], editable=True))
    assert result.status_code == 200, result.text[:200]
    with ZipFile(BytesIO(result.content)) as doc:
        assert len([f for f in doc.namelist() if f.startswith("word/embeddings/")]) == 3
        xml = etree.fromstring(doc.read("word/document.xml"))
        assert all(f"见上文第 {i} 项" in "".join(xml.itertext()) for i in range(1, 4))


def test_changed_project_preferences_during_system_word_export_require_a_fresh_review(lab, monkeypatch):
    from markush import routes
    client, base = mixed(lab)
    url = base+"/workspace/variables"
    original = routes.draft_docx

    def stale(*args, **kwargs):
        data = original(*args, **kwargs)
        pref = client.get(url).json()["stereo_preference"]
        changed = client.put(url+"/stereo", json=dict(scope="project", generation=pref["generation"], skip=True))
        assert changed.status_code == 200
        return data

    monkeypatch.setattr(routes, "draft_docx", stale)
    assert client.get(base+"/word?system_only=true").status_code == 409




@pytest.mark.parametrize("family", ["adjacent", "same"])
def test_default_definition_references_verified_joint_rings_once_including_each_stereoisomer(lab, family):
    from review_examples import series, table
    from test_workspace_review import save_first
    client, root, _ = lab
    core, inputs = series(family)
    if family == "same":
        inputs = inputs[-2:]
    base = save_first(client, root, table(inputs), core)
    url = base+"/workspace/manuscript"
    view = client.get(url).json()
    assert sum(bool(b.get("ring_reference")) for b in view["blocks"]) == 1
    assert len(view["definition_graphics"]) == len(inputs)
    for sections in (["definition"], ["definition","actual","audit"]):
        result = client.post(url+"/word", json=dict(digest=view["digest"], sections=sections,
                                                    variables=[c["key"] for c in view["variables"]], editable=True))
        assert result.status_code == 200, result.text[:150]
        with ZipFile(BytesIO(result.content)) as doc:
            assert len([f for f in doc.namelist() if f.startswith("word/embeddings/")]) == len(inputs)
            xml = etree.fromstring(doc.read("word/document.xml"))
            assert "共同成环" in "".join(xml.itertext())
    reply = client.get(base+"/word?chemdraw=true&system_only=true")
    assert reply.status_code == 200, reply.text[:150]
    with ZipFile(BytesIO(reply.content)) as doc:
        assert len([f for f in doc.namelist() if f.startswith("word/embeddings/")]) == len(inputs)+1




@pytest.mark.parametrize("fault", ["preview", "formula", "seal", "objects"])
def test_valid_but_reassigned_objects_previews_and_formula_are_blocked_even_if_fallback_requested(monkeypatch, fault):
    from fastapi import HTTPException
    from markush import chemdraw as cd
    from markush.word_delivery import render_word
    from markush.chemistry import molecule

    def render(*, draw=None):
        assert draw is not None
        doc = Document()
        for n, s in enumerate(("FC[*:3]", "NC[*:1]", "OC[*:1]")):
            draw(doc, molecule(s), 480, 230, 2, substituent=n > 0, description="case"+str(n))
        data = BytesIO()
        doc.save(data)
        return data.getvalue()

    original = cd.cdxml
    real_embed = cd.EditableFigures.embed

    def wrong(*args, **kwargs):
        return original(*args, **kwargs).replace(b'Element="9"', b'Element="17"')

    def switch(self, template):
        a, b = self.files[1][0], self.files[2][0]
        if fault == "preview":
            self._previews[a], self._previews[b] = self._previews[b], self._previews[a]
        elif fault == "objects":
            x, y = self.files[1:]
            self.files[1] = (x[0], y[1], *x[2:])
            self.files[2] = (y[0], x[1], *y[2:])
        data = real_embed(self, template)
        return data + b"changed" if fault == "seal" else data

    if fault == "formula":
        monkeypatch.setattr(cd, "cdxml", wrong)
    monkeypatch.setattr(cd.EditableFigures, "embed", switch)
    with pytest.raises(HTTPException) as failed:
        render_word(render, chemdraw=True, image_fallback=True, available=lambda: True,
                    figure_factory=cd.EditableFigures)
    assert failed.value.status_code == 409
