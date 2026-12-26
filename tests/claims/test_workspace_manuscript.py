from io import BytesIO
from zipfile import ZipFile

from docx import Document
import pytest

from markush.workspace_manuscript import SECTIONS
from tests.support.workspace_v2 import lab, post
from tests.support.workspace_review import save_first, apply
from tests.support.workspace_manuscript import manuscript


def write(client, url, view, block, **updates):
    item = {"digest": view["digest"], "key": block["key"], "action": "write", **updates}
    return post(client, url+"/edit", json=item)


def test_history_concurrency_and_anchor_integrity(lab):
    client, root, _ = lab
    url, initial = manuscript(client, root)
    claim, definition = initial["blocks"][:2]
    assert "片段 A1" in definition["text"]
    bad = {"digest": initial["digest"], "action": "write", "key": definition["key"]}
    for value in ["", "替换为其他文字", definition["text"]+"片段 A8", definition["text"].replace("R1", "X")]:
        assert client.post(url+"/edit", json={**bad, "text": value}).status_code == 400
    changed = write(client, url, initial, claim, text="修订后"+claim["text"])
    assert changed["blocks"][0]["manual"]
    assert client.post(url+"/edit", json={**bad, "text": definition["text"]}).status_code == 409
    other = write(client, url, changed, definition, text="另外，"+definition["text"])
    assert other["blocks"][0]["text"].startswith("修订后")
    assert len(other["history"]) == 2
    restored = post(client, url+"/history/"+str(changed["serial"]), json={"digest": other["digest"]})
    assert restored["serial"] > other["serial"] and not restored["blocks"][1]["manual"]
    assert restored["blocks"][0]["manual"]
    assert client.get(root+"/workspace").json()["project"]["head_id"] == initial["revision"]


def test_export_sections_and_conflicting_changes(lab):
    client, root, _ = lab
    url, view = manuscript(client, root)
    c = view["variables"][0]
    assert len(c["values"]) == 5 and c["categories"] and c["nested"]
    b = next(b for b in view["blocks"] if b["section"] == "maximum")
    view = write(client, url, view, b, text="在本实施方案中，"+b["text"])
    partial = dict(digest=view["digest"], variables=[c["key"]], sections=["actual"])
    result = client.post(url+"/word", json=partial)
    assert result.status_code == 200
    doc = Document(BytesIO(result.content))
    assert "甲基" in doc.paragraphs[-1].text and "在本实施方案中" not in doc.paragraphs[-1].text
    assert len(doc.inline_shapes) == len(c["values"]) == 5 and not doc.tables
    all_sections = {**partial, "sections": list(SECTIONS)}
    result = client.post(url+"/word", json=all_sections)
    assert result.status_code == 200, result.text[:120]
    doc = Document(BytesIO(result.content))
    txt = "".join(p.text for p in doc.paragraphs)
    assert txt.index("在本实施方案中") < txt.index("优选实施方案") < txt.index("附表")
    assert len(doc.tables[-1].rows) == 6 and len(doc.inline_shapes) > 4
    audit = client.post(url+"/word", json={**partial, "sections": ["audit"]})
    assert audit.status_code == 200
    appendix = Document(BytesIO(audit.content))
    key = "".join(p.text for p in appendix.paragraphs)
    assert "实际取值索引" in key and "（1）甲基" in key and "（5）" in key
    assert len(appendix.inline_shapes) == len(c["values"]) == 5
    assert "R1（1）" in appendix.tables[0].rows[1].cells[3].text
    assert client.post(url+"/word", json={**partial, "variables": ["1/R42"]}).status_code == 400
    assert client.post(url+"/word", json={**partial, "sections": ["wrong"]}).status_code == 400
    assert client.post(url+"/word", json={**partial, "digest": "0"*64}).status_code == 409
    assert client.post(url+"/suggest", json=dict(digest=view["digest"], variable=c["key"])).status_code == 409


def test_one_variable_never_leaks_another_and_old_manual_text_requires_choice(lab):
    client, root, _ = lab
    url, view = manuscript(client, root, True)
    c, other = view["variables"]
    assert c["key"] != other["key"]
    header = view["blocks"][0]
    view = write(client, url, view, header, text="总述"+header["text"])
    target = next(b for b in view["blocks"] if b["section"] == "maximum" and c["key"] in b["columns"])
    view = write(client, url, view, target, text="原人工稿"+target["text"])
    payload = dict(digest=view["digest"], sections=["actual"], variables=[other["key"]])
    result = client.post(url+"/word", json=payload)
    assert result.status_code == 200, result.text[:200]
    body = "".join(p.text for p in Document(BytesIO(result.content)).paragraphs)
    assert other["label"] in body and c["label"] not in body
    base = url.removesuffix("/workspace/manuscript")
    plan = post(client, base+"/workspace/variables/rename",
                json={"group": c["group"], "slot": c["slot"], "label": "Ra"})
    new_id = apply(client, base, plan)
    new_url = root+"/revisions/"+new_id+"/workspace/manuscript"
    assert client.get(url).status_code == 409
    next_view = client.get(new_url).json()
    assert next_view["blocks"][0]["text"].startswith("总述")
    conflict = next(b for b in next_view["blocks"] if b["key"] == target["key"])
    assert conflict["conflict"]["text"].startswith("原人工稿")
    bad = dict(digest=next_view["digest"], sections=["maximum"], variables=[c["key"]])
    assert client.post(new_url+"/word", json=bad).status_code == 409
    clean = write(client, new_url, next_view, conflict, action="reset")
    assert not any("conflict" in item for item in clean["blocks"])


def test_nested_picture_and_text_use_the_same_child_and_word_objects(lab):
    client, root, _ = lab
    series = ("ID,SMILES\nA,COc1ccc(F)cc1\nB,CCOc1ccc(F)cc1\nC,CCCOc1ccc(F)cc1\n"
              "D,CC(C)Oc1ccc(F)cc1\nE,C1CC1Oc1ccc(F)cc1\nF,NCCOc1ccc(F)cc1\n"
              "G,OCCOc1ccc(F)cc1\nH,Fc1ccc(OCc2ccccc2)cc1\n")
    base = save_first(client, root, series)
    url = base+"/workspace/manuscript"
    view = client.get(url).json()
    column = view["variables"][0]
    child = column["nested"][0]["variables"][0]
    child_text = next(item["l1_clause"] for item in column["children"] if item["variable"] == child)
    assert "烷基" in child_text and "氨基" in child_text and "芳基" not in child_text
    assert child_text in next(b["text"] for b in view["blocks"] if b["section"] == "maximum")
    export = client.post(url+"/word", json=dict(digest=view["digest"], sections=list(SECTIONS),
                                                 variables=[column["key"]], editable=True))
    assert export.status_code == 200, export.text[:100]
    assert export.headers["X-Markush-Word-Format"] == "chemdraw"
    with ZipFile(BytesIO(export.content)) as doc:
        assert len([f for f in doc.namelist() if f.startswith("word/embeddings/")]) >= 3


def test_advice_repairs_malformed_json_without_changing_observations(monkeypatch):
    from markush import workspace_manuscript as module
    monkeypatch.setattr(module, "can_advise", lambda feature: feature == "examples")
    replies = iter(["invalid", '{"indices":[1],"reason":"先核对支链"}'])
    monkeypatch.setattr(module.workbuddy_sdk, "complete", lambda *a, **kw: (next(replies), {}))
    column = dict(categories=[], additions=["正丙基", "异丙基"], values=[{"display": "甲基"}])
    assert module.advise(column, lambda: True)["choices"] == ["异丙基"]
    assert column["values"] == [{"display": "甲基"}]


def test_declared_length_zero_and_hydrogen_do_not_merge_or_expand(lab):
    client, root, _ = lab
    series = ("ID,SMILES\nA,Fc1ccc(-c2ccccn2)cc1\nB,Fc1ccc(Cc2ccccn2)cc1\n"
              "C,Fc1ccc(CCc2ccccn2)cc1\nD,c1ccc(CCc2ccccn2)cc1\n")
    base = save_first(client, root, series, "[R2]c1ccc([C0-C4]c2ccccn2)cc1")
    url = base+"/workspace/manuscript"
    view = client.get(url).json()
    chain, site = view["variables"]
    assert chain["label"] == "C0-C4" and not chain["additions"]
    assert chain["values"][0]["kind"] == "repeat_zero" and chain["values"][0]["ids"] == ["A"]
    assert site["values"][-1]["kind"] == "hydrogen" and site["values"][-1]["ids"] == ["D"]
    assert view["check"]["restored"] == 4 and view["check"]["extra"] == 2
    result = client.post(url+"/word", json=dict(digest=view["digest"], variables=[chain["key"]],
                                                sections=["maximum", "preferred", "audit"], editable=True))
    assert result.status_code == 200
    text = "".join(p.text for p in Document(BytesIO(result.content)).paragraphs)
    assert "单键或C1-C4直链亚烷基" in text and "C1-C6" not in text
    assert "优选为单键或C1-C2" in text and "重复次数为 0" in text
    assert "清单外结构 2 个" in text


def test_package_checks_wrong_order_and_text():
    from markush.workspace_word import verify_package
    doc = Document()
    doc.add_paragraph("模拟段落")
    buf = BytesIO()
    doc.save(buf)
    with pytest.raises(ValueError):
        verify_package(buf.getvalue(), ["0/R1#1"], [])
    with pytest.raises(ValueError):
        verify_package(buf.getvalue(), [], [(0, "不同段落")])


def test_review_and_manuscript_keep_identical_sources_after_edit_and_rename(lab, monkeypatch):
    from markush import workspace_review

    client, root, _ = lab
    url, first = manuscript(client, root, pairs=True)
    base = url.removesuffix("/workspace/manuscript")
    bindings = []
    original = workspace_review.bind_sources

    def record(columns, checked, groups):
        original(columns, checked, groups)
        bindings.append([c["source_digest"] for c in columns])

    monkeypatch.setattr(workspace_review, "bind_sources", record)

    def compare(path):
        bindings.clear()
        matrix = client.get(path+"/workspace/variables").json()
        desk = client.get(path+"/workspace/manuscript").json()
        assert len(bindings) == 2 and bindings[0] == bindings[1]
        # Final text assessment and formatted labels only exist at the writing desk.
        for row in desk["rows"]:
            assert row.pop("wording")
        for column in desk["variables"]:
            for value in column["values"]:
                value.pop("display")
        assert matrix["rows"] == desk["rows"]
        assert matrix["counts"] == desk["counts"]
        keys = ("key", "group", "slot", "label", "source_digest", "values")
        for actual, written in zip(matrix["variables"], desk["variables"], strict=True):
            assert {k: actual[k] for k in keys} == {k: written[k] for k in keys}
        return matrix

    start = compare(base)
    claim = first["blocks"][0]
    write(client, url, first, claim, text="合成验证"+claim["text"])
    assert compare(base) == start
    target = start["variables"][0]
    preview = post(client, base+"/workspace/variables/rename",
                   json=dict(group=target["group"], slot=target["slot"], label="Ra"))
    updated = root+"/revisions/"+apply(client, base, preview)
    assert client.get(url).status_code == client.get(base+"/workspace/variables").status_code == 409
    assert compare(updated)["variables"][0]["label"] == "Ra"


@pytest.mark.parametrize("intervene", ["edit", "head"])
def test_receipt_identifies_committed_text_after_other_writer(request, monkeypatch, intervene):
    from contextlib import contextmanager
    from markush.storage import decode, encode

    client, root, _ = request.getfixturevalue("lab")
    url, view = manuscript(client, root)
    store = client.app.state.store
    original = store.connection
    later = []

    @contextmanager
    def competing(write=False):
        # Only intervene on this manuscript's INSERT. Background jobs also open write transactions.
        inserted = []
        with original(write=write) as db:
            if write:
                def trace(sql):
                    if sql.lstrip().startswith("INSERT INTO workspace_manuscripts"):
                        inserted.append(True)
                db.set_trace_callback(trace)
            yield db
        if not inserted or later:
            return
        with original(write=True) as db:
            row = db.execute("SELECT * FROM workspace_manuscripts ORDER BY serial DESC LIMIT 1").fetchone()
            if not row:
                return
            later.append(row["serial"])
            if intervene == "head":
                db.execute("UPDATE projects SET head_id=NULL WHERE head_id=?", (view["revision"],))
            else:
                changes = decode(row["edits"])
                changes[view["blocks"][0]["key"]]["text"] = "乙另一次修改"
                db.execute("""INSERT INTO workspace_manuscripts(project_id,batch_id,revision_id,actor,created,edits)
                              VALUES(?,?,?,?,?,?)""", (*[row[k] for k in ("project_id","batch_id","revision_id","actor","created")],encode(changes)))

    monkeypatch.setattr(store, "connection", competing)
    first = write(client, url, view, view["blocks"][0], text="甲" + view["blocks"][0]["text"])
    assert later == [first["serial"]]
    assert first["blocks"][0]["text"].startswith("甲")
    assert first["history"][0]["serial"] == first["serial"]
    retry = client.post(url+"/edit", json={"digest": view["digest"], "key": view["blocks"][0]["key"],
                                           "action":"write","text":"重复"})
    assert retry.status_code == 409
    with original() as db:
        assert db.execute("SELECT COUNT(*) FROM workspace_manuscripts").fetchone()[0] == 1 + int(intervene=="edit")
