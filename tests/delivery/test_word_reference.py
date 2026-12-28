"""Read the actual published cross-references, independent of internal group names."""
from io import BytesIO
import re

from docx import Document
import pytest

from markush.contracts import Revision
from markush.exports.chemdraw import EditableFigures
from markush.exports.drafts import draft_docx
from markush.substituents.drawing.catalog import catalog
from markush.substituents.review.handlers import bound_review, workspace_fragments
from markush.work import calculate
from tests.support.fragment_networks import dataset


@pytest.mark.parametrize("editable", [False, True])
def test_ring_references_follow_the_published_formula_when_group_names_are_reversed(editable):
    groups, records = [], []
    for index, (name, core, inputs) in enumerate([
        ("式（I-2）", "NC([*:4])([*:5])C#N", ["NC1(CC1)C#N", "NC1(CCC1)C#N"]),
        ("式（I-1）", "CNC([*:4])([*:5])C#N", ["CNC1(CCO1)C#N", "CNC1(CCS1)C#N"]),
    ]):
        data = dataset(core, inputs)
        for row in data["records"]:
            row["id"] = f"{int(row['id']) + 2 * index:03d}"
            row["line"] += 2 * index
        records.extend(data["records"])
        groups.append(dict(data["formula"], name=name, assignments=catalog(data)["auto"]))
    rules = Revision(batch_id="b", stage=1, title="draft", groups=groups, scheme="grouped").model_dump()
    result = calculate(records, rules, [], lambda _: None)
    assert len(result["verified_ids"]) == 4
    bound = bound_review(records, rules, result, [])
    revision = dict(stage=1, fragment_selection=workspace_fragments.selection(bound, [], definition=True),
                    definition_columns=bound["variables"])
    opts = {"draw": EditableFigures().draw} if editable else {}
    doc = Document(BytesIO(draft_docx({}, revision, rules, result, [], **opts)))
    text = "\n".join(p.text for p in doc.paragraphs)
    refs = re.findall("见“(.*?)”的完整环图", text)
    assert len(refs) == 2
    for number, ref in enumerate(refs, 1):
        assert ref.startswith(f"式（I-{number}） · ")
        citations = [line for line in text.splitlines() if line.startswith(ref + " · ")]
        assert sorted(line.split("编号 ")[-1] for line in citations) == [
            f"{number * 2 - 1:03d}", f"{number * 2:03d}"
        ]
