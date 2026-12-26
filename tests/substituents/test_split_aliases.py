"""Equivalent traversals stay together from historical reads through nested edits and Word."""

from copy import deepcopy
from io import BytesIO

from docx import Document
import pytest

from markush.api.formulas.edits import update_group_fragment_references
from markush.chemistry import import_csv
from markush.contracts import Revision
from markush.revisions.mutations import term_key
from markush.substituents.fragments.split import (
    preview_fragment_split,
    prune_group_sub_definitions,
    replace_sub_definition_structure,
    trace_sub_definitions,
)
from markush.substituents.matching.site_mapping import migrate_definitions, site_map
from markush.work import calculate
from tests.support import stage_01
from tests.support.stage1_drawing import good, setup, wait_job

project_client = stage_01.project_client
CSV = b"ID,SMILES\nA,FCO\nB,FCO\n"
LEFT = "[*:1]CO"
RIGHT = "OC[*:1]"


def split(group, original=LEFT, template="[*:1]C[*:2]", parent_id=None):
    definition = preview_fragment_split(
        {"groups": [group]},
        original,
        template,
        replacement_format="smiles",
        group_name=group["name"],
        parent_id=parent_id,
    )["definition"]
    group.setdefault("sub_definitions", []).append(definition)
    return definition


def legacy():
    group = dict(name="G", core="F[*:1]", assignments={"A": [LEFT], "B": [RIGHT]}, combinations=None)
    definition = split(group)
    definition["options"] = [
        dict(
            value="O[*:2]",
            fragments=[dict(smiles=LEFT, input_ids=["A"]), dict(smiles=RIGHT, input_ids=["B"])],
        )
    ]
    return group


def assert_word_sources(client, url, expected):
    response = client.get(url + "/word")
    assert response.status_code == 200
    doc = Document(BytesIO(response.content))
    paragraphs = [p.text for p in doc.paragraphs]
    assert [p for p in paragraphs if "R1a为" in p] == [f"在一些实施方案中，R1a为{expected}。"]
    assert sum("上述含R1a的R1基团" in p for p in paragraphs) == 1
    if expected == "氨基":
        assert "在一些实施方案中，R1选自羟甲基。" in paragraphs
    draft = good(client.get(url))["stage1_draft"]
    assert draft["text_audit"]["ok"]
    (template,) = [item for item in draft["fragments"] if item.get("sub_role") == "template"]
    assert sorted(template["input_ids"]) == ["A", "B"]


@pytest.mark.parametrize("alias,limit", [(LEFT, None), (RIGHT, None), (RIGHT, RIGHT)])
def test_group_child_edit_updates_all_sources_without_crossing_groups(project_client, alias, limit):
    c, root, batch, _ = setup(project_client, CSV + b"C,ClCO\n")
    group = dict(
        name="G",
        core="F[*:1]",
        assignments={"A": [LEFT], "B": [alias]},
        combinations=[[limit]] if limit else None,
    )
    definition = split(group)
    other = dict(name="G2", core="Cl[*:1]", assignments={"C": [RIGHT]})
    head, _ = stage_01.save_rules(c, root, batch, [group, other])
    path = root + "/revisions/" + head
    request = dict(group="G", split_id=definition["id"], original="O[*:2]", replacement="N[*:2]")
    response = c.post(path + "/fragment", json=request)
    assert response.status_code == 409 and good(c.get(root))["project"]["head_id"] == head
    saved = good(stage_01.confirm_change(c, response))
    result = wait_job(c, root, saved["job_id"])
    new = root + "/revisions/" + saved["revision_id"]
    detail = good(c.get(new))
    changed, unaffected = detail["revision"]["data"]["groups"]
    assert changed["assignments"] == {"A": ["NC[*:1]"], "B": ["NC[*:1]"]}
    assert changed["combinations"] == ([["NC[*:1]"]] if limit else None)
    assert unaffected["assignments"] == other["assignments"]
    (item,) = changed["sub_definitions"]
    assert item["options"][0]["fragments"] == [dict(smiles="NC[*:1]", input_ids=["A", "B"])]
    assert set(result["missing_ids"]) == {"A", "B"}
    assert not {"assignment_not_allowed", "not_emitted"} & {i["code"] for i in result["validation"]["issues"]}
    assert good(c.get(path))["revision"]["data"]["groups"][0]["assignments"] == group["assignments"]
    assert_word_sources(c, new, "氨基")
    assert_word_sources(c, path, "羟基")


def test_legacy_aliases_are_one_option_on_reopen_and_export(project_client):
    c, root, batch, _ = setup(project_client, CSV)
    group = legacy()
    head, result = stage_01.save_rules(c, root, batch, [group])
    assert result["validation"]["status"] == "verified"
    url = root + "/revisions/" + head
    view = good(c.get(url))
    rules = view["revision"]["data"]
    (stored,) = rules["groups"][0]["sub_definitions"]
    assert stored["options"][0]["fragments"] == group["sub_definitions"][0]["options"][0]["fragments"]
    for parts in rules["groups"][0]["assignments"].values():
        (trace,) = trace_sub_definitions(rules["groups"][0], parts)
        assert trace["status"] == "verified" and trace["values"][0]["value"] == "O[*:2]"
    assert_word_sources(c, url, "羟基")
    assert good(c.get(url))["revision"]["data"] == rules


@pytest.mark.parametrize("move", [True, False])
def test_legacy_prune_or_move_preserves_unique_sources(move):
    group = legacy()
    before = deepcopy(group)
    new = deepcopy(group)
    if move:
        new.update(core="F[*:8]", assignments={"A": ["[*:8]CO"], "B": ["OC[*:8]"]})
        assert migrate_definitions(group, new, site_map(group, new)) == {group["sub_definitions"][0]["id"]}
    prune_group_sub_definitions(new)
    (item,) = new["sub_definitions"]
    (option,) = item["options"]
    (fragment,) = option["fragments"]
    assert fragment["input_ids"] == ["A", "B"]
    assert term_key(fragment["smiles"]) == term_key(new["assignments"]["A"][0])
    rules = Revision(batch_id="batch", stage=1, title="legacy", groups=[new]).model_dump()
    assert calculate(import_csv(CSV), rules, [], lambda _: None)["validation"]["status"] == "verified"
    assert group == before


def test_conflicting_aliases_cannot_be_silently_rewritten():
    group = legacy()
    (definition,) = group["sub_definitions"]
    a, b = definition["options"][0]["fragments"]
    definition["options"] = [dict(value="O[*:2]", fragments=[a]), dict(value="S[*:2]", fragments=[b])]
    before = deepcopy(group)
    (trace,) = trace_sub_definitions(group, [LEFT])
    assert trace["status"] == "ambiguous"
    with pytest.raises(ValueError):
        replace_sub_definition_structure(group, definition, "O[*:2]", "N[*:2]")
    assert group == before


def test_replacement_collision_is_rejected_before_mutation():
    group = legacy()
    before = deepcopy(group)
    with pytest.raises(ValueError):
        update_group_fragment_references(group, [], {LEFT: "NC[*:1]", RIGHT: "SC[*:1]"})
    assert before == group


def test_claim_scope_and_isotope_are_not_mixed():
    group = dict(
        name="G",
        core="F[*:1]",
        assignments={"A": [LEFT], "D": ["O[13CH2][*:1]"]},
        combinations=[[RIGHT], ["O[13CH2][*:1]"]],
    )
    claims = [dict(combinations={"G": [[RIGHT]], "G2": [[RIGHT]]})]
    assert update_group_fragment_references(group, claims, {LEFT: "NC[*:1]"})
    assert group["combinations"] == [["NC[*:1]"], ["O[13CH2][*:1]"]]
    assert claims[0]["combinations"] == {"G": [["NC[*:1]"]], "G2": [[RIGHT]]}
    assert group["assignments"]["D"] == ["O[13CH2][*:1]"]


def test_nested_edit_reaches_equivalent_ancestor_values_at_selected_slot():
    group = dict(
        name="G", core="F[*:1]", assignments={"A": ["[*:1]CCO"], "B": ["OCC[*:1]"]}, combinations=None
    )
    parent = split(group, "[*:1]CCO")
    source = parent["options"][0]["value"]
    child = split(group, source, "[*:2]C[*:3]", parent["id"])
    parent["options"][0]["value"] = "[*:2]CO" if source == "OC[*:2]" else "OC[*:2]"
    replacements = replace_sub_definition_structure(group, child, child["options"][0]["value"], "N[*:2]")
    update_group_fragment_references(group, [], replacements)
    assert group["assignments"] == {"A": ["NCC[*:1]"], "B": ["NCC[*:1]"]}
    assert len(group["sub_definitions"]) == 2
    for definition in group["sub_definitions"]:
        assert definition["options"][0]["fragments"][0]["input_ids"] == ["A", "B"]


@pytest.mark.parametrize("ids", [[], ["B", "A"], ["B", "extra"]])
def test_stale_or_duplicated_legacy_sources_cannot_be_migrated(ids):
    group = legacy()
    group["sub_definitions"][0]["options"][0]["fragments"][1]["input_ids"] = ids
    new = deepcopy(group)
    new.update(core="F[*:8]", assignments={"A": ["[*:8]CO"], "B": ["OC[*:8]"]})
    before = deepcopy(new)
    assert not migrate_definitions(group, new, site_map(group, new))
    assert new == before


def test_unscoped_edit_cannot_choose_between_equivalent_groups(project_client):
    c, root, batch, _ = setup(project_client, b"ID,SMILES\nA,FCO\nB,ClCO\n")
    groups = [
        dict(name="G", core="F[*:1]", assignments={"A": [LEFT]}),
        dict(name="G2", core="Cl[*:1]", assignments={"B": [RIGHT]}),
    ]
    head, _ = stage_01.save_rules(c, root, batch, groups)
    url = root + "/revisions/" + head
    response = c.post(url + "/fragment", json=dict(original=RIGHT, replacement="NC[*:1]"))
    assert response.status_code == 409 and "多个通式" in response.text
    assert good(c.get(root))["project"]["head_id"] == head


def test_nested_parent_conflict_does_not_modify_child():
    group = dict(name="G", core="F[*:1]", assignments={"A": ["[*:1]CCO"]}, combinations=None)
    parent = split(group, "[*:1]CCO")
    child = split(group, parent["options"][0]["value"], "[*:2]C[*:3]", parent["id"])
    parent["options"].append(dict(value="SC[*:2]", fragments=[dict(smiles="OCC[*:1]", input_ids=["A"])]))
    before = deepcopy(group)
    with pytest.raises(ValueError, match="不同的子 R 位组合"):
        replace_sub_definition_structure(group, child, child["options"][0]["value"], "N[*:2]")
    assert group == before
