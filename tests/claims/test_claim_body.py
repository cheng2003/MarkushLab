"""Claim content must be usable in audit workers without installing a Word renderer."""

from copy import deepcopy
import json
import subprocess
import sys

from markush.claims.body import stage1_claim_body
from markush.claims.outline import stage1_draft
from markush.contracts import Revision


def example_rules():
    first = ["Fc1cc(C)ccc1[*:1]"]
    second = ["Clc1cc(CC)ccc1[*:1]"]
    return Revision(
        batch_id="synthetic",
        stage=1,
        title="子项范围",
        groups=[dict(name="G", core="c1ccncc1[*:1]", assignments={"A": first, "B": second})],
        claims=[dict(id="base"), dict(id="child", parent="base", combinations={"G": [first]})],
    ).model_dump()


def test_body_and_range_audits_do_not_load_word_or_application_services():
    source = """
import json
import sys
from markush.claims.body import stage1_claim_body
from markush.claims.outline import stage1_draft
from markush.claims import scope_audit, scope_progress
from markush.revisions import validation

rules = json.load(sys.stdin)
result = stage1_claim_body(rules, stage1_draft(rules), include_scope=True)
assert len(result["scope_definitions"]) == 2 and result["text_audit"]["ok"]
assert validation.stage1_claim_body is scope_audit.stage1_claim_body is scope_progress.stage1_claim_body
assert not {"docx", "markush.exports", "markush.work", "markush.agents.providers", "fastapi"} & sys.modules.keys()
"""
    subprocess.run(
        [sys.executable, "-B", "-c", source], input=json.dumps(example_rules()), text=True, check=True
    )


def test_old_entry_points_share_the_same_assembler_and_figure_rules():
    from markush import export
    from markush.claims import definitions, fragment_sources
    from markush.exports import definitions as legacy, drafts, figures

    assert export.stage1_claim_body is drafts.stage1_claim_body is stage1_claim_body
    assert (
        export.stage1_formula_content is legacy.stage1_formula_content is definitions.stage1_formula_content
    )
    assert export._preferred_l3_sentence is definitions.preferred_l3_sentence
    assert figures.claim_fragment_size_class is fragment_sources.claim_fragment_size_class


def test_legacy_wording_hook_reaches_pure_audit_and_restores(monkeypatch):
    from markush import export

    rules = example_rules()
    draft = stage1_draft(rules)
    original = export.site_definition_paragraphs
    expected = stage1_claim_body(rules, draft, include_scope=True)

    def wrong_site(*args, **kwargs):
        paragraphs = original(*args, **kwargs)
        paragraphs[0]["text"] = paragraphs[0]["text"].replace("R1", "R8")
        return paragraphs

    with monkeypatch.context() as patch:
        patch.setattr(export, "site_definition_paragraphs", wrong_site)
        damaged = stage1_claim_body(rules, draft, include_scope=True)
        assert not damaged["text_audit"]["ok"]
        assert damaged["scope_definitions"][0]["partial"]
    assert stage1_claim_body(rules, draft, include_scope=True) == expected


def test_restricted_claim_retains_only_its_own_fragment_sources():
    rules = example_rules()
    original = deepcopy(rules)
    draft = stage1_draft(rules)
    content = stage1_claim_body(rules, draft, include_scope=True)
    base, child = content["scope_definitions"]
    assert child["parent"] == base["claim_id"] == "base"
    assert len(base["witness_candidates"]) == 2
    assert child["witness_candidates"] == [tuple(rules["groups"][0]["assignments"]["A"])]
    assert [row[-1] for row in content["inputs"]] == ["A、B", "A"]
    assert [item["input_ids"] for item in content["fragments"]] == [["A"], ["B"]]
    entries = {
        item["claim_id"]: item["fragment_sources"] for item in content["body"] if "fragment_sources" in item
    }
    assert list(entries["base"]) == ["片段 A1", "片段 A2"]
    assert list(entries["child"]) == ["片段 A1"]
    assert entries["child"]["片段 A1"]["input_ids"] == ["A"]
    assert not any(item["open_text"] for item in content["scope_definitions"])
    inherited = stage1_claim_body(rules, draft, inherit=True, include_scope=True)
    assert all(item["open_text"] for item in inherited["scope_definitions"])
    assert "药学上可接受的盐" in inherited["body"][0]["text"]
    assert "scope_definitions" not in stage1_claim_body(rules, draft)
    assert rules == original


def test_undefined_site_cannot_inherit_a_valid_scope_or_pollute_next_draft():
    rules = example_rules()
    rules["claims"][1]["combinations"] = {"G": [["F[*:7]"]]}
    failed = stage1_claim_body(rules, stage1_draft(rules), include_scope=True)
    assert not failed["text_audit"]["ok"]
    assert "R7" in failed["text_audit"]["issues"][0]
    assert [record["claim_id"] for record in failed["scope_definitions"]] == ["base"]
    other = example_rules()
    clean = stage1_claim_body(other, stage1_draft(other), include_scope=True)
    assert clean["text_audit"] == {"ok": True, "issues": []}
    assert len(clean["scope_definitions"]) == 2
