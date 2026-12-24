"""Automatic fragment levels are previews of the same checked, paired definitions as manual edits."""
from copy import deepcopy
from io import BytesIO
from time import monotonic

from docx import Document
import pytest

from markush import ai_preview
from markush.chemistry import molecule, rebuild
from markush.contracts import Revision
from markush.fragment_split import sub_definition_sources
from markush.fragment_tree import propose_tree
from tests.support.stage_01 import good, project_client, wait_job


PARTS = ["[*:2]c1ccc(OCCc2ccc("+x+")cc2)cc1" for x in ("F", "Cl", "Br")]


def group(values):
    return {"name": "s", "core": "c1ccccc1[*:2]", "assignments": {f"M{i}":[s] for i,s in enumerate(values)}}


def draft(values):
    return Revision(batch_id="a", stage=1, title="test", groups=[group(values)],
                    write_combination_limits=True).model_dump()


def save(client, project, values):
    g = group(values)
    csv = "id,SMILES\n" + "".join(f"{key},{rebuild(g['core'], terms)}\n" for key,terms in g["assignments"].items())
    batch = good(client.post(project+"/imports", files={"file": ("tree.csv", csv.encode(), "text/csv")}))
    wait_job(client, project, batch["job_id"])
    saved = good(client.post(project+"/revisions", json={
        "stage": 1, "batch_id": batch["batch_id"], "title": "test",
        "groups": [g], "write_combination_limits": True,
    }))
    wait_job(client, project, saved["job_id"])
    return project+"/revisions/"+saved["revision_id"]


def test_recursive_preview_is_read_only_and_ticket_creates_one_new_revision(project_client):
    client, project = project_client
    path = save(client, project, PARTS+["CCC[*:2]"])
    head = lambda: good(client.get(project))["project"]["head_id"]
    original = head()
    body = {"group":"s", "original":PARTS[0]}
    preview = good(client.post(path+"/fragment-split/tree", json=body))
    assert [q["variables"] for q in preview["layers"]] == [["R2a"], ["R2b"], ["R2c"]]
    assert preview["layers"][0]["retained_ids"] == ["M3"]
    assert not preview["limited"] and not preview["rejected"]
    assert all(q["matched_count"] == 3 for q in preview["layers"])
    assert head() == original
    second = good(client.post(path+"/fragment-split/tree", json=body))
    apply = {"choice":"strict", "confirmed":True, "preview_id":preview["preview_id"]}
    saved = good(client.post(path+"/changes/apply", json=apply))
    assert head() == saved["revision_id"] != original
    result = wait_job(client, project, saved["job_id"])
    assert result["exact"] and result["validation"]["status"] == "verified"
    assert result["draft_scope"]["complete"] and not result["draft_scope"]["extra_count"]
    # A retry of a committed ticket returns its receipt. Another preview
    # from the old head must never overwrite the new revision.
    assert good(client.post(path+"/changes/apply", json=apply)) == saved
    response = client.post(path+"/changes/apply", json={**apply,"preview_id":second["preview_id"]})
    assert response.status_code == 409
    assert head() == saved["revision_id"]
    new = project+"/revisions/"+head()
    claim = good(client.get(new))["stage1_draft"]
    assert claim["text_audit"]["ok"] and len(claim["sub_definitions"]) == 3
    assert not good(client.get(path))["stage1_draft"].get("sub_definitions")
    word = client.get(new+"/word")
    assert word.is_success
    doc = Document(BytesIO(word.content))
    text = "".join(p.text for p in doc.paragraphs)
    assert all(label in text for label in ("R2a", "R2b", "R2c"))
    assert len(doc.inline_shapes) >= 7


def test_only_observed_pairs_retained_and_repeated_values_remain_traceable():
    ff = ["[*:2]c1nc("+x+")cc("+y+")c1" for x,y in [("F","Cl"),("Cl","Br"),("C","F")]]
    before = draft(ff+ff[:1])
    original = deepcopy(before)
    new, report = propose_tree(before, ff[0])
    assert original == before
    layer, = report["layers"]
    definition, = new["groups"][0]["sub_definitions"]
    assert definition["display_mode"] == "paired"
    assert len(layer["variables"]) == 2 and len(layer["pairings"]) == 3
    assert sorted(p["ids"] for p in layer["pairings"]) == [["M0","M3"],["M1"],["M2"]]
    assert all(len(pair["values"]) == 2 for pair in layer["pairings"])


def test_previous_manual_level_can_be_extended_but_not_overwritten():
    new, _ = propose_tree(draft(PARTS), PARTS[0])
    definitions = new["groups"][0]["sub_definitions"]
    parent = definitions[0]
    del definitions[1:]
    anchor = next(iter(sub_definition_sources(parent, 0)))
    nested, _ = propose_tree(new, anchor, "s", parent["id"])
    extended = nested["groups"][0]["sub_definitions"]
    assert len(extended) == 3 and extended[1]["parent_id"] == parent["id"]
    assert definitions == [parent] and extended[0] == parent
    with pytest.raises(ValueError):
        propose_tree(new, PARTS[0])


@pytest.mark.parametrize("pattern", ["[*:2]C1CC2(CC1)CCC({})CC2", "[*:2]c1ccc2cc({})ccc2c1"])
def test_spiro_or_fused_system_kept_whole(pattern):
    ff = [pattern.format(x) for x in ("F", "N", "O")]
    new, report = propose_tree(draft(ff), ff[0])
    layer, = report["layers"]
    assert molecule(layer["figure"]).GetRingInfo().NumRings() == 2
    assert layer["matched_count"] == 3


def test_ambiguous_parent_does_not_offer_an_apply_ticket(project_client):
    client, project = project_client
    ff = ["[*:2]c1ccc(F)cc1", "[*:2]c1ccccc1", "[*:2]c1ccc(Cl)cc1"]
    path = save(client, project, ff)
    report = good(client.post(path+"/fragment-split/tree", json={"original":ff[0]}))
    assert report["blocked"] and "preview_id" not in report
    assert len(report["layers"]) == 1


def test_ambiguous_child_trims_only_unverified_tail(project_client):
    client, project = project_client
    ff = ["[*:2]COc1cc(F)cc("+x+")c1" for x in ("F","N","O")]
    path = save(client, project, ff)
    report = good(client.post(path+"/fragment-split/tree", json={"original":ff[0]}))
    assert len(report["layers"]) == 1 and report["rejected"] == 1
    assert "preview_id" in report


def test_no_varying_tail_ambiguous_group_deadline_or_cancellation():
    with pytest.raises(ValueError):
        propose_tree(draft(PARTS[:1]*2), PARTS[0])
    old = draft(PARTS)
    old["groups"].append({**group(PARTS), "name":"duplicate"})
    with pytest.raises(ValueError, match="唯一"):
        propose_tree(old, PARTS[0])
    with pytest.raises(ValueError, match="上限"):
        propose_tree(old, PARTS[0], "s", deadline=monotonic()-1)
    signal = ai_preview.Preview()
    with ai_preview.bind(signal):
        signal.stopped.set()
        with pytest.raises(ai_preview.PreviewCancelled):
            propose_tree(old, PARTS[0], "s")
