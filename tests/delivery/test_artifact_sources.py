"""Adversarial Word checks, using only synthetic inputs and local suggestions."""

import io
import json
import re
from itertools import product
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest
from docx import Document
from docx.document import Document as DocumentClass
from docx.table import _Cell
from fastapi import HTTPException
from fastapi.testclient import TestClient
from rdkit import Chem

from markush.app import create_app
from markush.chemistry import molecule
from markush.claims import layer_review
from markush.exports import chemdraw as cd, figures
from markush.exports.delivery import render_word
from tests.support.stage_02 import EXTRA, OBSERVED, create_reviewed_base, layered_rule
from tests.support.workflow import HEADERS, PASSWORD, good, login, upload, wait_job
from tests.support.workspace_review import apply


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    with TestClient(create_app(tmp_path), headers=HEADERS) as client:
        client.app.state.store.add_user("reviewer", PASSWORD)
        login(client, "reviewer")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "合成成品核对"}))["id"]
        yield client, project


def revision(client, project, rows, groups):
    csv = "id,SMILES\n" + "".join(f"{i},{s}\n" for i, s in rows.items())
    batch = good(
        client.post(project + "/imports?start=validate_only", files={"file": ("test.csv", csv, "text/csv")})
    )
    receipt = good(
        client.post(
            project + "/revisions",
            json=dict(
                stage=1,
                title="合成基础稿",
                batch_id=batch["batch_id"],
                groups=groups,
                write_combination_limits=True,
            ),
        )
    )
    assert wait_job(client, project, receipt["job_id"])["exact"]
    return project + "/revisions/" + receipt["revision_id"]


def paragraphs(response):
    assert response.status_code == 200, response.text[:200] if not response.is_success else ""
    return [p.text for p in Document(io.BytesIO(response.content)).paragraphs]


def embedded(data):
    with ZipFile(io.BytesIO(data)) as archive:
        for path in archive.namelist():
            if path.startswith("word/embeddings/"):
                params = Chem.CDXMLParserParams()
                params.format = Chem.CDXMLFormat.CDX
                yield from Chem.MolsFromCDXML(cd.read_cdx_stream(archive.read(path)), params)


@pytest.mark.parametrize("cross", [False, True])
def test_child_limits_can_be_reconstructed_from_visible_word_alone(workspace, cross):
    client, project = workspace
    data, base = create_reviewed_base(client, project)
    refs = []
    for kind in ("case", "support"):
        document = upload(client, project, kind, "Example 1 - synthetic")
        refs.append(good(client.get(project + f"/documents/{document}/evidence"))[0]["id"])
    rule = layered_rule(data, base, *refs)
    if cross:
        rule["claims"][1]["combinations"] = {"式 I": [OBSERVED[0], EXTRA]}
        rule["write_combination_limits"] = False
    receipt = good(client.post(project + "/revisions", json=rule))
    result = wait_job(client, project, receipt["job_id"])
    assert [r["structure_count"] for r in result["claim_ranges"]] == [4, 2 if cross else 3]
    path = project + "/revisions/" + receipt["revision_id"]
    assert good(client.get(path))["layering_draft"]["text_audit"]["ok"]
    for edit in (False, True):
        response = client.get(path + "/word", params={"chemdraw": edit})
        text = paragraphs(response)
        assert bool(list(embedded(response.content))) == edit
        child = text[
            next(i for i, p in enumerate(text) if p.startswith("2. 根据")) : text.index(
                "分层修改与结构核对记录"
            )
        ]
        rows = set()
        for line in child:
            if re.match(r"\d+）", line):
                terms = dict(re.findall(r"(R[12])(?:选自|为)([^，。]+)", line))
                rows.update(product(terms["R1"].split("或"), terms["R2"].split("或")))
        assert rows == (
            {("氟", "甲基"), ("氯", "乙基")} if cross else {("氟", "甲基"), ("氟", "乙基"), ("氯", "甲基")}
        )


def test_renamed_parent_never_aliases_its_upper_child(workspace, monkeypatch):
    client, project = workspace
    path = revision(
        client,
        project,
        {"1": "COc1ccccc1", "2": "N#CCOc1ccccc1", "3": "COCc1ccccc1"},
        [
            dict(
                name="式 I",
                core="c1ccccc1[*:3]",
                assignments={"1": ["CO[*:3]"], "2": ["N#CCO[*:3]"], "3": ["COC[*:3]"]},
            )
        ],
    )
    plan = good(
        client.post(path + "/workspace/variables/rename", json=dict(group="式 I", slot="R3", label="R3a"))
    )
    base = apply(client, path, plan)
    good(client.post(project + "/revisions/" + base + "/review", json={}))
    upload(
        client, project, "case", "Claim 1. R3 is selected from C1-C3 alkoxy, optionally substituted by cyano."
    )
    upload(client, project, "support", "Example 1. Cyano-substituted methoxy.")

    def propose(prompt, _):
        payload = json.loads(prompt.split("\n", 1)[1])
        return {
            "suggestions": [
                dict(
                    candidate_id=payload["candidates"][0]["id"],
                    case_ids=[payload["case_pages"][0]["id"]],
                    support_ids=[payload["support_pages"][0]["id"]],
                    reason="合成意见。",
                    category_max=3,
                )
            ]
        }

    monkeypatch.setattr(layer_review, "workbuddy_api_available", lambda *a: True)
    monkeypatch.setattr(layer_review, "request_suggestions", propose)
    url = project + "/layering/upper"
    url += "/" + good(client.post(url, json={"revision_id": base}))["ids"][0]
    view = good(client.get(url))
    (definition,) = view["upper"]["definitions"]
    (child,) = definition["variables"]
    assert child != "R3a" and view["draft"]["text_audit"]["ok"]
    assert child in definition["figure"]
    for edit in (False, True):
        response = client.get(url + "/word", params={"chemdraw": edit})
        text = paragraphs(response)
        assert any(f"上述含{child}的R3a基团" in line for line in text)
        assert f"式（I-1） R3a（{child}）" in text
        assert "母位内部编号 R3，对应显示名 R3a。" in text
        if edit:
            labels = {
                a.GetProp("atomLabel")
                for mol in embedded(response.content)
                for a in mol.GetAtoms()
                if a.HasProp("atomLabel")
            }
            assert {child, "R3a"} <= labels

    # A stored opinion from an earlier version must not be certified under
    # ambiguous names. Preserve it rather than renaming an existing draft.
    from markush.storage import decode, encode

    identifier = url.rsplit("/", 1)[-1]
    with client.app.state.store.connection(write=True) as db:
        opinion = decode(db.execute("SELECT body FROM opinions WHERE id=?", (identifier,)).fetchone()[0])
        old = opinion["upper_draft"]["definitions"][0]
        old["variables"] = ["R3a"]
        old["figure"] = old["figure"].replace(child, "R3a")
        db.execute("UPDATE opinions SET body=? WHERE id=?", (encode(opinion), identifier))
    for edit in (False, True):
        response = client.get(url + "/word", params={"chemdraw": edit})
        assert response.status_code == 409 and "重名" in response.json()["detail"]


@pytest.mark.parametrize("fault", ["drop", "mirror", "missing", "overlap", "moved", "intact", "stereo"])
def test_editable_geometry_is_bound_to_original_molecule(monkeypatch, fault):
    cut = fault not in {"drop", "mirror", "stereo"}
    mol = molecule("O=C([*:2])C[*:1]" if cut else "F[C@H](Cl)Br")
    original = cd.cdxml

    def altered(mol, **kwargs):
        if fault == "mirror":
            return original(molecule("F[C@@H](Cl)Br"), **kwargs)
        root = ET.fromstring(original(mol, **kwargs))
        if cut:
            page = root.find("page")
            a, b = page.findall("curve")
            if fault == "missing":
                page.remove(a)
            if fault == "overlap":
                a.set("CurvePoints", b.get("CurvePoints"))
            if fault == "moved":
                a.set("CurvePoints", " ".join(str(float(v) + 12) for v in a.get("CurvePoints").split()))
        elif fault == "drop":
            del root.find(".//b[@Display]").attrib["Display"]
        return ET.tostring(root)

    monkeypatch.setattr(cd, "cdxml", altered)

    def render(*, draw=None):
        doc = Document()
        (draw or figures.add_structure_image)(
            doc, mol, 680, 360, 1.8, substituent=cut, paragraph=doc.add_paragraph()
        )
        buf = io.BytesIO()
        doc.save(buf)
        return buf.getvalue()

    def export():
        return render_word(
            render,
            chemdraw=True,
            image_fallback=True,
            available=cd.word_available,
            figure_factory=cd.EditableFigures,
        )

    if fault in {"intact", "stereo"}:
        data, mode = export()
        (actual,) = embedded(data)
        assert mode == "chemdraw"
        if not cut:
            assert Chem.MolToSmiles(actual) == "F[C@H](Cl)Br"
    else:
        with pytest.raises(HTTPException) as error:
            export()
        assert error.value.status_code == 409


@pytest.mark.parametrize("edit", [False, True])
@pytest.mark.parametrize("phase", ["source", "early", "png", "late"])
def test_two_fixed_drawings_cannot_trade_places(workspace, monkeypatch, edit, phase):
    client, project = workspace
    rows = {"001": "CCC", "002": "CCN"}
    path = revision(
        client, project, rows, [dict(name=i, core=s, assignments={i: []}) for i, s in rows.items()]
    )
    download = path + "/word?chemdraw=" + str(edit)
    before = client.get(download)
    assert before.status_code == 200
    if edit:
        assert [Chem.MolToSmiles(m) for m in embedded(before.content)] == list(rows.values())
    if phase == "source":
        from markush.exports import drafts

        original = drafts.add_fixed_structures

        def swap(doc, groups, references, **kwargs):
            groups = [dict(g, core=h["core"]) for g, h in zip(groups, reversed(groups))]
            return original(doc, groups, references, **kwargs)

        monkeypatch.setattr(drafts, "add_fixed_structures", swap)
    elif phase == "png":
        target = cd if edit else figures
        render = target.render_structure_png

        def swap(mol, *args, **kwargs):
            return render(molecule({"CCC": "CCN", "CCN": "CCC"}[Chem.MolToSmiles(mol)]), *args, **kwargs)

        monkeypatch.setattr(target, "render_structure_png", swap)
    elif phase == "early":
        original = figures._draw_structure

        def swap(drawer, mol, *args):
            return original(drawer, molecule({"CCC": "CCN", "CCN": "CCC"}[Chem.MolToSmiles(mol)]), *args)

        monkeypatch.setattr(figures, "_draw_structure", swap)
    else:
        save = DocumentClass.save

        def swap(doc, stream):
            if edit:
                a, b = [r for p in doc.paragraphs for r in p.runs if "__" in r.text]
                a.text, b.text = b.text, a.text
            else:
                a, b = doc._element.xpath(".//a:blip")
                key = next(iter(a.attrib))
                a.attrib[key], b.attrib[key] = b.attrib[key], a.attrib[key]
            save(doc, stream)

        monkeypatch.setattr(DocumentClass, "save", swap)
    assert client.get(download).status_code == 409


@pytest.mark.parametrize("edit", [False, True])
@pytest.mark.parametrize("phase", ["early", "late"])
def test_source_numbers_cannot_trade_places(workspace, monkeypatch, edit, phase):
    client, project = workspace
    path = revision(
        client,
        project,
        {"001": "FC", "002": "FCC"},
        [dict(name="甲", core="F[*:1]", assignments={"001": ["C[*:1]"], "002": ["CC[*:1]"]})],
    )
    url = path + "/workspace/variables"
    body = dict(digest=good(client.get(url))["digest"], variables=["0/R1"], editable=edit, actual=False)
    before = client.post(url + "/word", json=body)
    assert before.status_code == 200
    assert {cell.text for cell in Document(io.BytesIO(before.content)).tables[0].columns[2].cells[1:]} == {
        "001",
        "002",
    }
    trans = {"001": "002", "002": "001"}
    prop = _Cell.text
    if phase == "early":
        monkeypatch.setattr(
            _Cell, "text", prop.setter(lambda cell, value: prop.fset(cell, trans.get(value, value)))
        )
    else:
        save = DocumentClass.save

        def swap(doc, stream):
            for cell in doc.tables[0].columns[2].cells[1:]:
                cell.text = trans[cell.text]
            save(doc, stream)

        monkeypatch.setattr(DocumentClass, "save", swap)
    result = client.post(url + "/word", json=body)
    # Fault injected inside the exporter. Return no document or internal detail.
    assert result.status_code == 500
    assert result.json() == {"detail": "内部数据校验失败，请保留当前操作并联系管理员。"}
    assert "content-disposition" not in result.headers


@pytest.mark.parametrize("mode", ["first", "second", "ordinary", "observe", "legacy"])
def test_exclusion_must_hold_in_each_claim_and_in_saved_word(workspace, mode):
    from markush.storage import encode, decode

    client, project = workspace
    ordinary = mode == "ordinary"
    pair = ["CBr", "CCl"] if ordinary else ["C[C@H](Br)C#N", "C[C@@H](Br)C#N"]
    values = {str(i): s for i, s in enumerate(pair)}
    group = dict(
        name="甲",
        core="C[*:12]" if ordinary else "CC([*:12])C#N",
        assignments={"0": ["Br[*:12]"], "1": ["Cl[*:12]" if ordinary else "Br[*:12]"]},
    )
    path = revision(client, project, values, [group])
    good(client.post(path + "/review", json={}))
    doc = upload(client, project, "prior", "Example 1. Synthetic structure for comparison.")
    target = pair[int(mode == "second")]
    good(
        client.post(
            project + f"/documents/{doc}/evidence",
            json=dict(page=1, label="合成构型", section="example", excerpt="合成核对。", smiles=target),
        )
    )
    url = project + "/prior-art"
    plan = dict(
        base_revision_id=path.split("/")[-1],
        document_ids=[doc],
        excluded_structures=[] if mode in {"observe", "legacy"} else [target],
    )

    def state():
        with client.app.state.store.connection() as db:
            return (
                db.execute("select count(*) from jobs").fetchone()[0],
                [tuple(r) for r in db.execute("select id,data,reviewed_at from revisions")],
                db.execute("select head_id from projects").fetchone()[0],
            )

    initial = state()
    pre = good(client.post(url + "/preview", json=plan))
    assert [h["smiles"] for row in pre["before"] for h in row["matches"]] == [target]
    response = client.post(
        url + "/revisions",
        json=dict(plan=plan, preview_token=pre["preview_token"], reason="合成现有技术对照核验。"),
    )
    if mode in {"first", "second"}:
        assert pre["blocked"] and any("排除" in issue["reason"] for issue in pre["findings"])
        assert response.status_code == 409 and state() == initial
        return
    assert not pre["blocked"]
    saved = good(response)["revision_id"]
    result_path = project + "/revisions/" + saved
    if mode == "legacy":
        with client.app.state.store.connection(write=True) as db:
            rules = decode(db.execute("select data from revisions where id=?", (saved,)).fetchone()[0])
            rules["prior_review"]["excluded_structures"] = [target]
            db.execute("update revisions set data=? where id=?", (encode(rules), saved))
        unchanged = state()
        assert client.post(result_path + "/review", json={"note": "重查历史排除。"}).status_code == 409
        for edit in (True, False):
            assert client.get(result_path + "/word", params={"chemdraw": edit}).status_code == 409
        assert unchanged == state()
        restored = good(client.post(path + "/restore", params={"expected_head": saved}))
        wait_job(client, project, restored["job_id"])
        unchanged = state()
        retry = client.post(result_path + "/restore", params={"expected_head": restored["revision_id"]})
        assert retry.status_code == 409
        assert state() == unchanged
        return
    good(client.post(result_path + "/review", json={"note": "逐号核对合成证据。"}))
    result = good(client.get(result_path))["job"]["result"]
    expected = pair[1:] if ordinary else pair
    assert set(result["generated_smiles"]) == set(expected)
    assert set(result["covered_ids"]) == ({"1"} if ordinary else {"0", "1"})
    assert all(set(c["structures"]) == set(expected) for c in result["claim_ranges"])
    assert [h["smiles"] for row in result["prior_comparison"] for h in row["matches"]] == (
        [] if ordinary else [target]
    )
    for edit in (True, False):
        response = client.get(result_path + "/word", params={"chemdraw": edit})
        text = paragraphs(response)
        assert bool(list(embedded(response.content))) == edit
        assert "逐号核对合成证据。" in text
        if ordinary:
            body = text[text.index("权利要求草稿") : text.index("修订与结构核对记录")]
            assert any("氯" in line for line in body) and all("溴" not in line for line in body)
    if ordinary:
        earlier = good(client.post(path + "/restore", params={"expected_head": saved}))
        wait_job(client, project, earlier["job_id"])
        restored = good(client.post(result_path + "/restore", params={"expected_head": earlier["revision_id"]}))
        result = wait_job(client, project, restored["job_id"])
        assert set(result["generated_smiles"]) == set(expected)
        assert set(result["covered_ids"]) == {"1"}


@pytest.mark.parametrize("stage", ["upper", "layered", "prior"])
@pytest.mark.parametrize("edit", [False, True])
def test_later_claims_reject_a_source_swap_before_both_renderers(workspace, monkeypatch, stage, edit):
    from markush.exports import drafts

    client, project = workspace
    rows = {"001": "CCC", "002": "CCN", "003": "FC", "004": "FCC"}
    groups = [dict(name=i, core=rows[i], assignments={i: []}) for i in ("001", "002")]
    groups.append(dict(name="甲", core="F[*:1]", assignments={"003": ["C[*:1]"], "004": ["CC[*:1]"]}))
    path = revision(client, project, rows, groups)
    good(client.post(path + "/review", json={}))
    base = path.rsplit("/", 1)[-1]
    doc = upload(client, project, "case", "Claim 1. R1 is alkyl. Example 1. Local synthetic test.")
    if stage == "upper":
        monkeypatch.setattr(layer_review, "workbuddy_api_available", lambda *a: True)
        monkeypatch.setattr(layer_review, "request_suggestions", lambda *a: {"suggestions": []})
        url = project + "/layering/upper"
        path = url + "/" + good(client.post(url, json={"revision_id": base}))["ids"][0]
    elif stage == "layered":
        evidence = good(client.get(project + f"/documents/{doc}/evidence"))[0]["id"]
        data = good(client.get(path))["revision"]["data"]
        plan = dict(
            stage=2,
            title="分层稿",
            batch_id=data["batch_id"],
            groups=groups,
            claims=[{"id": "C1"}, {"id": "C2", "parent": "C1", "groups": ["甲"]}],
            case_evidence_ids=[evidence],
            parent_id=base,
            reason="本案合成对照，独立项范围保持不变。",
        )
        receipt = good(client.post(project + "/revisions", json=plan))
        wait_job(client, project, receipt["job_id"])
        path = project + "/revisions/" + receipt["revision_id"]
    else:
        prior = upload(client, project, "prior", "Example 1. Synthetic structure for comparison.")
        plan = dict(base_revision_id=base, document_ids=[prior])
        preview = good(client.post(project + "/prior-art/preview", json=plan))
        receipt = good(
            client.post(
                project + "/prior-art/revisions",
                json=dict(plan=plan, preview_token=preview["preview_token"], reason="合成对照。"),
            )
        )
        path = project + "/revisions/" + receipt["revision_id"]
    url = path + "/word"
    params = {"chemdraw": edit, "image_fallback": True}
    clean = client.get(url, params=params)
    assert clean.status_code == 200
    assert bool(list(embedded(clean.content))) == edit
    original = drafts.add_fixed_structures

    def swap(doc, groups, references, **kwargs):
        assert [g["core"] for g in groups] == ["CCC", "CCN"]
        changed = [dict(g, core=h["core"]) for g, h in zip(groups, reversed(groups))]
        return original(doc, changed, references, **kwargs)

    monkeypatch.setattr(drafts, "add_fixed_structures", swap)
    assert client.get(url, params=params).status_code == 409


@pytest.mark.parametrize("edit", [False, True])
@pytest.mark.parametrize("actual", [False, True])
def test_variable_figure_cannot_trade_places(workspace, monkeypatch, edit, actual):
    from markush.substituents.review import word

    client, project = workspace
    path = revision(
        client,
        project,
        {"001": "FC", "002": "FCC"},
        [dict(name="甲", core="F[*:1]", assignments={"001": ["C[*:1]"], "002": ["CC[*:1]"]})],
    )
    url = path + "/workspace/variables"
    body = dict(digest=good(client.get(url))["digest"], variables=["0/R1"], editable=edit, actual=actual)
    original = word.figure_value
    observed = {}

    def record(item):
        value = original(item)
        observed[item["id"]] = value
        return value

    monkeypatch.setattr(word, "figure_value", record)
    valid = client.post(url + "/word", json=body)
    assert valid.status_code == 200
    first, second = observed.values()
    assert first and second and first != second
    swapped = {first: second, second: first}
    monkeypatch.setattr(word, "figure_value", lambda item: swapped[original(item)])
    result = client.post(url + "/word", json=body)
    # Fault injected inside the exporter. Return no document or internal detail.
    assert result.status_code == 500
    assert result.json() == {"detail": "内部数据校验失败，请保留当前操作并联系管理员。"}
    assert "content-disposition" not in result.headers


@pytest.mark.parametrize("core,smiles", [("F[*:1][*:2]Cl", "FCl"), ("N[*:1][*:2]C#N", "NC#N")])
def test_reviewed_system_word_names_pending_fragment_sources(workspace, core, smiles):
    client, project = workspace
    group = dict(name="甲", core=core, assignments={"012": ["R1=[*:1][*:3]", "R2=[*:3][*:2]"]})
    path = revision(client, project, {"012": smiles}, [group])
    good(client.post(path + "/review", json={}))
    for edit in (False, True):
        text = paragraphs(client.get(path + "/word", params={"chemdraw": edit, "system_only": True}))
        assert any("程序核验通过" in p and "人工已确认" in p for p in text[:4])
        assert "片段来源待核对 1 条，编号 012。请对照附录核查完整片段或切口。" in text[:4]
        assert any("完整片段或切口待核对" in p for p in text[-3:])


@pytest.mark.parametrize("symmetric", [True, False])
def test_variable_words_keep_orientation_and_pending_ids_after_skip(workspace, symmetric):
    from tests.support.review_examples import series, table
    from tests.support.workspace_review import save_first

    client, project = workspace
    core, values = series("adjacent")
    if symmetric:
        core = "NC([*:6])C([*:7])N"
        values = ["NC1C(N)CCO1", "NC1C(N)OCC1", "NC1C(N)CCC1"]
    path = save_first(client, project, table(values[:3]), core)
    if symmetric:
        row = good(client.get(path + "/workspace/variables"))["rows"][0]
        plan = good(client.post(path + "/workspace/assignments/row-preview",
                                json=dict(group=row["groups"][0], line=row["line"], operation="swap", pair=[6, 7])))
        path = project + "/revisions/" + apply(client, path, plan)
    url = path + "/workspace/variables"
    data = good(client.get(url))
    (column,) = data["variables"]
    assert len(column["values"]) == (2 if symmetric else 3)
    row = data["rows"][0]
    good(client.put(url + "/stereo", json=dict(scope="records", generation=0, skip=True, lines=[row["line"]])))
    current = good(client.get(url))
    assert [r["status"] for r in current["rows"]] == ["skipped", "review", "review"]
    for edit, actual in product((False, True), repeat=2):
        options = dict(digest=current["digest"], variables=[column["key"]], actual=actual, editable=edit)
        text = paragraphs(client.post(url + "/word", json=options))
        assert any("已跳过构型提醒" in p and "001" in p for p in text)
        observed = [p for p in text if p.startswith("待核对编号 ") or "相对代表图反向" in p]
        expected = ["待核对编号 002 · 原始构型未指定", "待核对编号 003 · 原始构型未指定"]
        if symmetric:
            expected.append("第 1 项 · 编号 002 相对代表图反向，实际连接 R6 → 原子 2、R7 → 原子 3。")
        assert observed == expected


@pytest.mark.parametrize("tag", ["vanish", "webHidden", "specVanish"])
def test_word_hidden_runs_rejected_on_save_and_embedding(monkeypatch, tag):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from markush.exports.manuscript_audit import save_checked
    from markush.exports.word_objects import EmbeddingAudit

    doc = Document()
    cell = doc.add_table(rows=1, cols=1).cell(0, 0)
    run = cell.paragraphs[0].add_run("编号 012")
    flag = OxmlElement("w:" + tag)
    flag.set(qn("w:val"), "off")
    run._r.get_or_add_rPr().append(flag)
    assert save_checked(doc)
    save = DocumentClass.save

    def conceal(document, target):
        del flag.attrib[qn("w:val")]
        save(document, target)

    monkeypatch.setattr(DocumentClass, "save", conceal)
    with pytest.raises(ValueError, match="隐藏"):
        save_checked(doc)
    with pytest.raises(ValueError, match="隐藏"):
        EmbeddingAudit._paragraphs(doc._element, {})
