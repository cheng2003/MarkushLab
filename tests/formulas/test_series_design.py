"""Whole-series design review. Synthetic inputs and temporary databases only."""
import json
from itertools import product
from time import monotonic

import pytest

from markush.chemistry import import_csv, molecule
from markush.design_variables import observed_patterns, pendant_rings
from markush.formula_design import public_result
from markush.total_formula import propose_total_formula, reference_alignment
from tests.support.stage_01 import good, project_client, save_rules, wait_job


def csv(smiles):
    return ("id,SMILES\n" + "".join(f"S{i},{s}\n" for i,s in enumerate(smiles))).encode()


def rings():
    return csv([x+"c1ccc(C(=O)N2CCCCCCO"+"C"*n+"2)cc1" for n,x in product((6,7,8),("F","Cl","Br"))])


def variations():
    return ["N#Cc1c(F)c(Cl)cc(C)c1","N#Cc1cc(Cl)c(F)c(C)c1",
            "N#Cc1c(F)c(Cl)c(F)c(C)c1","N#Cc1cc(Cl)cc(C)c1"]


def run(data, **kwargs):
    rows = import_csv(data, retain_unspecified=True)
    assert not any(row["problems"] for row in rows)
    return propose_total_formula(rows, **kwargs)


def test_ambiguous_ring_is_presented_first_but_never_certified():
    result = run(rings())
    for variant in [result, run(rings(), deep=True, previous=json.loads(json.dumps(result)))]:
        s = variant["summary"]
        assert s["largest_ring"] == 14 and s["verified"] == 9 and s["priority_review"]
        assert s["validation"] == "needs_correction" and not s["clean"]
        assert s["flagged_ids"] == ["S0", "S1", "S2"]
        assert s["repeats"] == [{"label":"C6-C8", "lower":6, "upper":8}]
        assert len(s["projection_examples"]) == 3
        for item in s["projection_examples"]:
            left, right = item["projections"]
            assert not set(left["atoms"]) & set(right["atoms"])
            assert len(left["atoms"]) == len(right["atoms"]) == 6
            assert left["anchors"] == right["anchors"]
        assert any(d["summary"]["clean"] and d["summary"]["largest_ring"] == 6 for d in variant["designs"])
        assert "_resume" not in public_result(variant)


@pytest.mark.parametrize("fused", [False, True])
def test_recover_two_implicit_methylene_columns_and_repeat(fused):
    prefix, end = ("FC1CN2CCCC", "2C1") if fused else ("FC(=O)N1CCC", "1")
    data = csv([prefix+x+"CC"+y+"C"*length+end for x,y,length in product("CO","CN",(6,7))])
    candidate = run(data)
    s = candidate["summary"]
    assert candidate["kind"] == "ring_mixed" and s["verified"] == 8
    assert s["largest_ring"] >= 14 and s["extra"] == 0
    assert sorted(candidate["group"]["atom_choices"].values()) == [["C","N"],["C","O"]]
    assert bool(s["clean"]) is fused
    if not fused:
        assert s["flagged_ids"] and s["projection_examples"]


def test_repeated_positions_keep_exact_masks_and_do_not_invent_missing_counts():
    result = run(csv(variations()))
    pattern, = result["summary"]["position_patterns"]
    assert pattern["counts"] == [0,1,2]
    assert {tuple(d["positions"]) for d in pattern["masks"]} == {(),("R1",),("R2",),("R1","R2")}
    sparse = run(csv(variations()[2:]))
    assert sparse["summary"]["position_patterns"][0]["counts"] == [0,2]
    assert sparse["summary"]["validation"] == "expanded" and sparse["summary"]["extra"] == 2
    limited, = [d for d in sparse["designs"] if d["summary"].get("observed_only")]
    assert limited["summary"]["clean"] and limited["summary"]["extra"] == 0
    assert limited["groups"] == [sparse["group"]]
    assert observed_patterns({"core":"Cc1cc(C#N)c([*:1])c(Cl)c1[*:2]",
                              "assignments":{"A":["F[*:1]", "F[*:2]"], "B":["[*:1]", "[H][*:2]"]}}) == []


def test_variable_ring_label_preserves_amide_and_all_attachments():
    inputs = ["N#Cc1cc(F)c(NC(=O)"+g+")cc1Cl" for g in ("C2CCC2","C2CCCC2","C2COCC2","C2CCNCC2")]
    chosen = run(csv(inputs))
    assert chosen["summary"]["clean"] and chosen["summary"]["ring_variables"] == ["环A"]
    assert "NC(=O)" in chosen["group"]["core"]
    assert chosen["summary"]["verified"] == 4
    assert chosen["kind"] == "ring_choice"


def test_ring_with_side_chain_keeps_its_r_number_for_future_splits():
    assert pendant_rings({"core":"N#Cc1ccc([*:1])cc1","assignments":{
        "A":["C1CCCCC1[*:1]"], "B":["CC1CCCC1[*:1]"]}}) is None


def test_grouped_scope_requires_both_independent_bridged_ends():
    from markush.formula_design import _unique_bridge_ends, verified_grouped_limits

    rows = import_csv(csv(["Fc1ccc(Cc2ccccn2)cc1","Fc1ccc(CCc2ccccn2)cc1","CCO"]))
    group = {"name":"A","core":"Fc1ccc([*:1])cc1.[*:2]c1ccccn1",
             "assignments":{"S0":["C([*:1])[*:2]"],"S1":["C(C[*:1])[*:2]"]}}
    extra = {"name":"B","core":"CCO","assignments":{"S2":[]}}
    result = verified_grouped_limits(rows,[group,extra])
    assert result and result["summary"]["verified"] == 3 and result["summary"]["observed_only"]
    assert not _unique_bridge_ends({**group,"core":"[*:1]c1ccccn1.[*:2]c1ccccn1"},rows[:2])
    assert not verified_grouped_limits(rows,[{**group,"assignments":{"S0":["C([*:1])[*:2]"],
                                                                      "S1":["C([*:1])[*:2]"]}},extra])


def prepare(client, project, raw):
    uploaded = good(client.post(project+"/imports", files={"file":("input.csv",raw,"text/csv")}))
    groups = [g for c in wait_job(client, project, uploaded["job_id"])["candidates"] for g in c["groups"]]
    revision, _ = save_rules(client, project, uploaded["batch_id"], groups)
    path = project+"/revisions/"+revision+"/total-formula"
    job = good(client.post(path))["job_id"]
    return path, revision, job, wait_job(client, project, job)


def test_position_conflict_survives_preview_and_cannot_be_adopted(project_client):
    client, project = project_client
    path, revision, job, result = prepare(client, project, rings())
    assert result["summary"]["priority_review"]
    route = path+"/designs/primary"
    preview = good(client.get(route, params={"job_id":job}))
    assert preview["blocked"]
    assert client.post(route,json={"job_id":job,"preview":preview["preview"]}).status_code==409
    assert good(client.get(project))["project"]["head_id"] == revision


def test_explicit_limits_survive_adoption_without_touching_original(project_client):
    client, project = project_client
    path, revision, job, result = prepare(client, project, csv(variations()[2:]))
    limited = next(d for d in result["designs"] if d["summary"].get("observed_only"))
    route = path+"/designs/"+limited["id"]
    preview = good(client.get(route, params={"job_id":job}))
    assert not preview["blocked"]
    assert good(client.get(project))["project"]["head_id"] == revision
    saved = good(client.post(route,json={"job_id":job,"preview":preview["preview"]}))
    version = good(client.get(project+"/revisions/"+saved["revision_id"]))
    assert version["revision"]["data"]["write_combination_limits"] is True
    assert version["job"]["result"]["draft_scope"]["extra_count"] == 0
    assert not good(client.get(project+"/revisions/"+revision))["revision"]["data"]["write_combination_limits"]


def test_cached_reference_indices_order_and_not_started_rows_are_preserved():
    rows = import_csv(rings())
    mols = [molecule(r["key"]) for r in rows]
    a = reference_alignment(rows,mols,monotonic()+8)
    assert a["states"].count("reference") == 1
    previous = {"reference_id":a["reference_id"], "rows":{}, "not_started":["S8","S4"]}
    b = reference_alignment(rows,mols,monotonic()+8,previous=previous)
    assert b["maps"] == a["maps"] and b["states"] == a["states"]


def test_scaffold_network_adds_a_real_two_ring_alternative_without_clearing_scope_risk(monkeypatch):
    data = csv([x+"c1ncc(NC(=O)c2ccc("+r+")cc2)cc1"
                for x,r in [("C","OC3CCCCC3"), ("Cl","OC3CCCC3"), ("F","OC3CCOCC3")]])
    with monkeypatch.context() as mock:
        mock.setattr("markush.scaffold_network.shared_scaffolds", lambda *args, **kwargs: [])
        before = run(data)
    after = run(data)
    assert after["search"]["exact_candidates"] > before["search"]["exact_candidates"]
    assert after["search"]["network"]["exact"] == 1
    addition, = [d for d in after["designs"] if d["kind"] == "network"]
    assert addition["summary"]["verified"] == 3 and not addition["summary"]["clean"]
    assert molecule(addition["groups"][0]["core"]).GetRingInfo().NumRings() == 2
    assert after["group"] == before["group"]


def test_network_never_uses_sample_count_as_whole_batch_coverage():
    inputs = [("C"*i)+"c1ncc(NC(=O)c2ccc(OC3CCCCC3)cc2)cc1" for i in range(1, 13)]
    missed = run(csv(inputs + ["C"*35+"C1CCCCC1C2CCCCC2"]))
    assert missed["search"]["network"]["seeds"] == 12
    assert missed["search"]["network"].get("exact", 0) == 0
    assert missed.get("kind") != "network"


def test_rechecking_the_same_input_rebuilds_the_optional_observed_limit(project_client):
    client, project = project_client
    data = csv(variations()[2:])
    prepare(client, project, data)
    second = "/api/projects/"+good(client.post("/api/projects",json={"name":"再传一次"}))["id"]
    _, _, _, repeated = prepare(client, second, data)
    assert repeated["search"]["mode"] == "rechecked"
    assert not repeated["summary"]["clean"]
    assert any(d["summary"].get("observed_only") for d in repeated["designs"])
