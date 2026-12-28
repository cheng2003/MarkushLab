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
    for value in ("正文取值图示与来源", "甲基 · 1 次 · 编号 001", "乙基 · 1 次 · 编号 002"):
        assert expected.count(value) == whole.count(value) == 1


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
