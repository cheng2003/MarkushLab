"""Review source evidence against synthetic, named inputs."""

import pytest
from markush.claims.body import stage1_claim_body
from markush.claims.outline import stage1_draft
from markush.revisions.mutations import combo_key
from markush.substituents.review import fragments
from markush.substituents.fragments.split import site_fragments_in_group
from tests.support import stage_01
from tests.support.stage1_drawing import setup, start, good, wait_job

project_client = stage_01.project_client


@pytest.mark.parametrize("alias", ["[*:1]CO", "OC[*:1]"])
def test_split_preview_and_applied_sources_share_port_identity(project_client, alias):
    c, root, batch, _ = setup(project_client, b"ID,SMILES\nA,FCO\n")
    group = dict(name="G", core="F[*:1]", assignments={"A": ["[*:1]CO"]}, combinations=[["OC[*:1]"]])
    head, _ = stage_01.save_rules(c, root, batch, [group])
    url = root + "/revisions/" + head + "/fragment-split"
    body = dict(group="G", original=alias, template="[*:1]C[*:2]", format="smiles")
    plan = good(c.post(url + "/preview", json=body))
    assert plan["matched_molecule_count"] == plan["total_site_fragments"] == 1
    assert plan["matched_fragments"][0]["input_ids"] == ["A"]
    saved = good(c.post(url, json=body))
    result = wait_job(c, root, saved["job_id"])
    assert result["verified_ids"] == ["A"] and not result["validation"]["issues"]
    path = root + "/revisions/" + saved["revision_id"]
    rules = good(c.get(path))["revision"]["data"]
    body_result = stage1_claim_body(rules, stage1_draft(rules))
    assert body_result["text_audit"]["ok"]
    assert [r[-1] for r in body_result["inputs"]] == ["A"]
    (definition,) = rules["groups"][0]["sub_definitions"]
    assert definition["options"][0]["fragments"][0]["input_ids"] == ["A"]
    assert c.post(path + "/fragment-split/preview", json=body).status_code == 400


@pytest.mark.parametrize("other", ["OC[*:2]", "O[13CH2][*:1]", "O[C@@H](F)[*:1]", "[2H][*:1]"])
def test_non_equivalent_sources_never_inherit_ids(other):
    part = "[H][*:1]" if other.startswith("[2H]") else "O[C@H](F)[*:1]" if "@" in other else "OC[*:1]"
    result = site_fragments_in_group(dict(assignments={"A": [part]}, combinations=[[other]]), 1)
    assert not any(result.values())


@pytest.mark.parametrize("prefer_skip", [False, True])
def test_missing_mapping_never_qualifies_as_stereo_only(project_client, monkeypatch, prefer_skip):
    c, root, batch, _ = setup(project_client, b"ID,SMILES\na,NC(F)(Cl)CCO\n")
    g = dict(name="G", core="NC(F)(Cl)C[*:1][*:2]", assignments={"a": ["R1=C([*:1])[*:3]", "R2=O[*:3]"]})
    head, _ = stage_01.save_rules(c, root, batch, [g])
    url = root + "/revisions/" + head + "/workspace/variables"
    body = dict(scope="records", generation=0, skip=True, lines=[2])
    assert good(c.get(url))["rows"][0]["stereo_only"]
    if prefer_skip:
        assert good(c.put(url + "/stereo", json=body))["counts"]["skipped"] == 1
        body["generation"] = 1
    monkeypatch.setattr(fragments, "_mapped_source", lambda *args: False)
    for _ in range(2):
        packet = good(c.get(url))
        (row,) = packet["rows"]
        assert row["reasons"] and row["status"] == "review" and not row.get("stereo_only")
        assert packet["counts"]["review"] == 1 and packet["counts"]["skipped"] == 0
        assert c.put(url + "/stereo", json=body).status_code == 409


def test_symmetric_redraw_explains_port_direction_before_confirmation(project_client):
    c, root, batch, path = setup(project_client, b"ID,SMILES\nA,NC1C(N)CCO1\n")
    core = "NC([*:6])C([*:7])N"
    g = dict(name="G", core=core, assignments={"A": ["C(C[*:7])O[*:6]"]})
    head, _ = stage_01.save_rules(c, root, batch, [g])
    body, trial = start(c, root, path, head, core)
    plan = good(c.post(path + "/preview", json=body))
    assert plan["strict"]["requires_confirmation"]
    assert (
        c.post(
            path + "/apply", json=dict(expected_head=head, preview_id=plan["preview_id"], confirmed=False)
        ).status_code
        == 409
    )
    assert good(c.get(root))["project"]["head_id"] == head
    if trial["auto"]["A"] != g["assignments"]["A"]:
        (change,) = plan["strict"]["drawing_summary"]["ownership_changes"]
        assert change["id"] == "A"
        assert change["before"][0]["attachment_by_slot"] == {"R6": 1, "R7": 2}
        assert change["after"][0]["attachment_by_slot"] == {"R6": 2, "R7": 1}


@pytest.mark.parametrize("variable", [False, True])
def test_reverse_joint_values_preserve_direction_and_source_atoms(project_client, variable):
    c, root, batch, _ = setup(project_client, b"ID,SMILES\n203a,NC1(CCO1)C#N\n203b,NC1(CCO1)C#N\n")
    anchor = "[C:1]" if variable else "C"
    assignments = {"203a": ["[*:4]CCO[*:5]"], "203b": ["[*:4]OCC[*:5]"]}
    group = dict(name="G", core=f"N{anchor}([*:4])([*:5])C#N", assignments=assignments)
    if variable:
        group.update(x_sites=1, atom_choices={"X1": ["C"]})
        for parts in assignments.values():
            parts.append("X1=C")
    head, result = stage_01.save_rules(c, root, batch, [group])
    assert result["verified_ids"] == ["203a", "203b"]
    url = root + "/revisions/" + head
    saved = good(c.get(url))["revision"]["data"]["groups"][0]
    assert saved["assignments"] == assignments
    assert combo_key(assignments["203a"]) != combo_key(assignments["203b"])
    packet = good(c.get(url + "/workspace/variables"))
    assert [r["id"] for r in packet["rows"]] == ["203a", "203b"]
    for row in packet["rows"]:
        cells = [cell for key, cell in row["cells"].items() if key.startswith("0/R")]
        slots = {slot for key in row["cells"] if key.startswith("0/R") for slot in key[2:].split("+")}
        assert slots == {"R4", "R5"}
        for (value,) in cells:
            assert value["atoms"] == [2, 3, 4] and value["attachments"] == [1]
