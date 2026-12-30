"""The same checked definition must appear in both Word entry points."""
from io import BytesIO
from zipfile import ZipFile

import pytest
from lxml import etree

from tests.support.review_examples import table
from tests.support.workspace_review import save_first
from tests.support import workspace_v2

lab = workspace_v2.lab


def text_of(response):
    assert response.status_code == 200, response.text[:120]
    with ZipFile(BytesIO(response.content)) as word:
        root = etree.fromstring(word.read("word/document.xml"))
        return "".join(root.itertext())


@pytest.mark.parametrize("editable", [False, True])
def test_single_formula_short_values_have_the_same_definition_sources(lab, editable):
    client, root, _ = lab
    base = save_first(client, root, table(["NC(C)C#N", "NC(CC)C#N"]), "NC([*:1])C#N")
    url = base + "/workspace/manuscript"
    view = client.get(url).json()
    manual = client.post(url+"/word", json=dict(
        digest=view["digest"], sections=["definition", "figures"], variables=["0/R1"], editable=editable))
    expected = text_of(manual)
    whole = text_of(client.get(base + "/word?system_only=true&chemdraw=" + str(editable).lower()))
    for body in (expected, whole):
        assert "甲基" in body and "乙基" in body
        assert "正文取值图示与来源" not in body and "共同成环结构图" not in body
        assert "次 · 编号" not in body
    assert view["definition_graphics"] == []
    audit = text_of(client.post(url+"/word", json=dict(
        digest=view["digest"], sections=["definition", "audit"], variables=["0/R1"], editable=editable)))
    assert "实际取值索引" in audit
    for value in ("甲基", "乙基", "001", "002"):
        assert value in audit


def test_repeated_fluorine_is_text_in_default_body_and_traceable_in_audit(lab):
    client, root, _ = lab
    ids = [f"M{i:03d}" for i in range(1, 16)]
    inputs = "ID,SMILES\n" + "".join(f"{key},NC(F)C#N\n" for key in ids)
    base = save_first(client, root, inputs, "NC([*:1])C#N")
    url = base + "/workspace/manuscript"
    view = client.get(url).json()
    options = dict(digest=view["digest"], variables=["0/R1"], editable=False)
    manual = client.post(url+"/word", json=dict(options, sections=["definition", "figures"]))
    for body in (text_of(manual), text_of(client.get(base+"/word?system_only=true"))):
        assert "氟" in body and "正文取值图示与来源" not in body
        assert not any(key in body for key in ids)
    assert view["definition_graphics"] == []
    assert view["variables"][0]["values"][0]["ids"] == ids
    audit = text_of(client.post(url+"/word", json=dict(options, sections=["audit"])))
    assert "氟" in audit and all(key in audit for key in ids)


def test_editable_ring_alias_roundtrips_in_label_and_nickname(lab):
    from markush.exports.chemdraw import read_cdx_stream
    client, root, _ = lab
    base = save_first(client, root, table(["C1CCCCC1c1ccc(F)cc1", "C1COCC1c1ccc(F)cc1"]), "[环A]c1ccc(F)cc1")
    url = base + "/workspace/manuscript"
    view = client.get(url).json()
    for result in (
        client.post(url+"/word", json=dict(
            digest=view["digest"], sections=["definition", "figures"], variables=["0/R1"], editable=True)),
        client.get(base + "/word?system_only=true&chemdraw=true"),
    ):
        assert "环A" in text_of(result)
        assert result.headers["X-Markush-Word-Format"] == "chemdraw"
        with ZipFile(BytesIO(result.content)) as word:
            streams = [read_cdx_stream(word.read(k)) for k in word.namelist() if k.startswith("word/embeddings/")]
            assert any(s.count("环A".encode()) >= 2 for s in streams)
