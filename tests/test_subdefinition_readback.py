"""Synthetic Stage 1 drafts. The rendered split, its concrete values and the template must agree."""
from io import BytesIO

import pytest
from docx import Document

from markush import export
from markush.chemistry import import_csv, rebuild
from markush.contracts import Revision
from markush.fragment_split import preview_fragment_split
from markush.stage1_names import naming_issues
from markush.stage1_validation import clean_stage1
from markush.work import calculate


def sample(mode="paired", *, nested=False, terms=None):
    core = "c1ccncc1[*:1]"
    terms = terms or ["Fc1cc(C)ccc1[*:1]", "Clc1cc(CC)ccc1[*:1]"]
    template = "[*:1]c1ccc([*:2])cc1[*:3]"
    if nested:
        terms = ["[*:1]c1ccc(OCCF)cc1", "[*:1]c1ccc(OCCCl)cc1"]
        template = "[*:1]c1ccc([Y2])cc1"
    assignments = {key: [term] for key, term in zip("AB", terms, strict=True)}
    rules = Revision(batch_id="synthetic", stage=1, title="拆分正文",
                     groups=[dict(name="G", core=core, assignments=assignments)]).model_dump()
    definitions = rules["groups"][0]["sub_definitions"]
    split = preview_fragment_split(rules, terms[0], template, group_name="G",
                                   replacement_format="smiles", display_mode=mode)["definition"]
    definitions.append(split)
    if nested:
        branch = split["options"][0]["value"]
        definitions.append(preview_fragment_split(
            rules, branch, "[*:2]OC[*:3]", group_name="G", replacement_format="smiles",
            parent_id=split["id"])["definition"])
    data = "id,SMILES\n" + "".join(f"{key},{rebuild(core, parts)}\n" for key, parts in assignments.items())
    return rules, import_csv(data.encode())


def check(rules, records):
    result = calculate(records, rules, [], lambda _: None)
    content = export.stage1_claim_body(rules, export.stage1_draft(rules), include_scope=True)
    return result, content


def assert_blocked(rules, records):
    result, content = check(rules, records)
    assert result["exact"] and not clean_stage1(result)
    assert not content["text_audit"]["ok"]
    assert not result["draft_scope"]["complete"] and not result["validation"]["checks"]["fragments"]
    assert not content["scope_definitions"][0]["children"]
    assert result["validation"]["status"] == "needs_correction"
    return result


@pytest.mark.parametrize("mode", ["paired", "independent", "legacy"])
def test_intact_split_obeys_printed_pairing_even_with_legacy_column_sentences(mode):
    rules, records = sample("independent" if mode == "legacy" else mode)
    if mode == "legacy":
        del rules["groups"][0]["sub_definitions"][0]["display_mode"]
    result, content = check(rules, records)
    assert content["text_audit"]["ok"] and result["draft_scope"]["complete"]
    if mode == "paired":
        assert clean_stage1(result)
    else:
        assert result["validation"]["status"] == "expanded"
        assert len(result["draft_scope"]["extra_examples"]) == 2


def test_old_shared_columns_and_implicit_hydrogen_are_read_as_independent():
    rules, records = sample("independent", terms=["Fc1cc(F)ccc1[*:1]", "c1ccccc1[*:1]"])
    del rules["groups"][0]["sub_definitions"][0]["display_mode"]
    result, content = check(rules, records)
    assert any("各自独立地选自H或氟" in part.get("text", "") for part in content["body"])
    assert content["text_audit"]["ok"] and result["draft_scope"]["complete"]
    assert len(result["draft_scope"]["extra_examples"]) == 2


@pytest.mark.parametrize("damage", ["pair", "column", "missing", "orphan", "figure", "mother", "nested", "nested_parent"])
def test_altered_sentences_do_not_inherit_the_metadata_verdict(monkeypatch, damage):
    nested = damage.startswith("nested")
    rules, records = sample("independent" if damage == "column" else "paired", nested=nested)
    before, content = check(rules, records)
    assert content["text_audit"]["ok"] and before["draft_scope"]["complete"]
    if damage != "column":
        assert clean_stage1(before)
    render = export.site_definition_paragraphs

    def altered(*args, **kwargs):
        paragraphs = render(*args, **kwargs)
        edits = [p for p in paragraphs if p.get("fragment_edit", {}).get("split_id")
                 and bool(p["fragment_edit"].get("nested")) == nested]
        if damage in {"pair", "column"}:
            block = next(p for p in edits if "甲基" in p["text"])
            block["text"] = block["text"].replace("甲基", "乙基")
        elif damage == "missing":
            paragraphs.remove(edits[-1])
        elif damage == "orphan":
            paragraphs.insert(3, {"text": "3）R1a为乙基，R1b为氟。", "role": "limit"})
        elif damage == "figure":
            edits[0]["text"] = edits[0]["text"].replace(edits[0]["fragment_edit"]["template_label"], "片段 A1")
        elif damage == "mother":
            block = next(p for p in paragraphs if "上述含" in p["text"])
            block["text"] = block["text"].replace("R1a", "R9a")
        elif damage == "nested_parent":
            edits[0]["text"] = edits[0]["text"].replace("上述Y2", "上述R9")
        else:
            edits[1]["text"] = "1）" + edits[2]["text"].split("）", 1)[1]
        return paragraphs

    monkeypatch.setattr(export, "site_definition_paragraphs", altered)
    assert_blocked(rules, records)


def test_same_labels_on_a_different_template_graph_are_not_a_verified_drawing():
    rules, records = sample()
    rules["write_combination_limits"] = True
    definition, = rules["groups"][0]["sub_definitions"]
    # Retain all atom indices and CX labels but change a ring atom.
    definition["figure"] = definition["figure"].replace("c1", "n1", 1)
    assert not naming_issues(rules)
    result = assert_blocked(rules, records)
    assert result["draft_scope"]["limited_groups"] == ["G"]
    raw = export.draft_docx({"name": "test"}, {"id": "test", "stage": 1}, rules, result, [])
    text = "".join(p.text for p in Document(BytesIO(raw)).paragraphs)
    assert "待核对稿" in text and "程序核验尚未通过" in text and export.COMBINATION_LIMIT_INTRO in text
