"""Position variation is a choice of one landing per end, not several substituents."""
from itertools import product

import pytest
from markush.chemistry import import_csv, molecule, normalize_markush_smiles, rebuild
from markush.stage1_drawing import catalog
from markush.variable_attachment import diagram, expand
from test_stage_01 import project_client
from test_stage1_drawing import setup,good,save,wait_job


LEFT = ('O=C1NCc2c({})cccc21','O=C1NCc2cc({})ccc21','O=C1NCc2ccc({})cc21','O=C1NCc2cccc({})c21')
RIGHT = ('c3ccc(C(=O)NC)cc3','c3cccc(C(=O)NC)c3','c3ccccc3C(=O)NC')


def formula(text):
    return dict(core=normalize_markush_smiles(text), x_sites=None, atom_choices=None)


def ring_rule(group):
    view = diagram(group)
    return dict(basis=view["basis"], ends=[
        dict(site=end["site"], anchor=end["anchor"], targets=max(end["rings"],key=len))
        for end in view["ends"] if end["rings"]], pairs=[])


def records():
    data = ["ID,SMILES"]
    for i,j,k in product(range(4),range(3),range(2)):
        data.append(f"M{i}{j}{k},"+LEFT[i].format(("CO","OC")[k]+RIGHT[j]))
    return import_csv("\n".join(data).encode(),retain_unspecified=True)


@pytest.mark.parametrize("number",[8,37])
def test_two_ended_relocation_and_direction(number):
    group = formula(LEFT[0].format(f"[*:{number}]"+RIGHT[0]))
    rows = records()
    base = dict(formula=group,records=rows,history={},protected=[])
    assert len(catalog(base)["auto"])==2
    rule = ring_rule(group)
    assert sorted(len(d["targets"]) for d in rule["ends"]) == [4,5]
    assert len(expand(group,rule)) == 12
    for seq in [rows,rows[::-1]]:
        result = catalog({**base,"records":seq,"formula":dict(group,positions=rule)})
        assert not result["pending"] and len(result["auto"])==24
        for row in seq:
            key = row["id"]
            actual = result["landings"][result["auto_landing"][key]]["core"]
            assert actual == formula(LEFT[int(key[1])].format(f"[*:{number}]"+RIGHT[int(key[2])]))["core"]
            assert rebuild(actual,result["auto"][key])==row["key"]


def test_stale_basis_or_impossible_target_is_rejected():
    group = formula("Fc1ccccc1[*:5]")
    rule = ring_rule(group)
    with pytest.raises(ValueError):
        expand(formula("Clc1ccccc1[*:5]"),rule)
    rule["ends"][0]["targets"].append(999)
    with pytest.raises(ValueError):
        expand(group,rule)


def position_job(client,root,path,group,head=None,rule=None):
    request = dict(core=group["core"],expected_head=head)
    view = good(client.post(path+"/sites",json=request))
    rule = rule or ring_rule(group)
    assert rule["basis"]==view["basis"]
    job = good(client.post(path,json={**request,"positions":rule}))
    assert not job["ai_available"]
    return dict(job_id=job["job_id"],expected_head=head),wait_job(client,root,job["job_id"])


def test_position_round_trip_exclusion_and_recheck(project_client):
    group = formula(LEFT[0].format("[*:48]"+RIGHT[0]))
    data = ("ID,SMILES\n"+"".join(f"{r['id']},{r['key']}\n" for r in records())).encode()
    client, root, _, path = setup(project_client,data)
    body,trial=position_job(client,root,path,group)
    assert len(trial["auto_ids"])==24
    body["excluded_ids"]=["M000"]
    result=good(client.post(path+"/preview",json=body))["strict"]
    assert result["drawing_summary"]["verified"]==result["scope_covered"]==23
    assert len(result["drawing_summary"]["position_groups"])==12
    head=save(client,path,body)
    rules=good(client.get(root+"/revisions/"+head))["revision"]["data"]
    assert all(g["attachment"]["template"]==group["core"] for g in rules["groups"])
    assert all(rebuild(g["core"],terms)==next(r["key"] for r in records() if r["id"]==key)
               for g in rules["groups"] for key,terms in g["assignments"].items())
    _,next_trial=position_job(client,root,path,group,head)
    assert next_trial["excluded_ids"]==["M000"]
    specific = rules["groups"][0]
    rename = client.post(root+"/revisions/"+head+"/workspace/variables/rename",
                         json=dict(group=specific["name"],slot="R48",label="L4"))
    assert set(good(rename)["ids"])==set(specific["assignments"])
    assert client.post(path+"/preview",json=body).status_code==409


def test_distinct_positions_are_not_merged_for_the_same_hydrogen_or_fragment(project_client):
    group = formula("Fc1ccccc1[*:5]")
    data = b"ID,SMILES\na,Fc1ccccc1\nb,Fc1ccc(Br)cc1\nc,Fc1ccccc1Br\nd,Fc1ccccc1"
    client,root,_,path = setup(project_client,data)
    body,t = position_job(client,root,path,group)
    assert len(t["landings"]) == 3
    assert sum(len(v["equivalents"])+1 for v in t["landings"].values()) == 5
    assert t["auto"]["b"] == t["auto"]["c"] and t["auto_landing"]["b"]!=t["auto_landing"]["c"]
    family, = t["families"]
    assert family["ids"]==["a","d"] and len(family["options"])==3
    choice=family["options"][1]
    selected=dict(family=family["key"],option=choice["key"],ids=["a","d"])
    assert client.post(path+"/preview",json=dict(body,selections=[dict(selected,option="invented")])).status_code==409
    head=save(client,path,dict(body,selections=[selected]))
    again,trial=position_job(client,root,path,group,head)
    assert set(trial["undoable_ids"])=={"a","d"}
    assert [o["landing_core"] for f in trial["families"] for o in f["options"]
            if "a" in o["suggested_ids"]]==[choice["landing_core"]]
    head=save(client,path,dict(again,undo_ids=["d"],selections=[dict(selected,ids=["a"])],lock=True))
    _,trial=position_job(client,root,path,group,head)
    assert trial["protected_ids"]==["a"] and "d" not in trial["undoable_ids"]


def test_distinct_variables_same_ring_restricted_combinations_and_conflicts():
    group = formula("Fc1c([*:7])ccc([*:14])c1")
    rule = ring_rule(group)
    a,b = rule["ends"]
    x,y,*_ = sorted(set(a["targets"]) & set(b["targets"]))
    assert all(len(set(case["landing"]))==2 for case in expand(group,rule))
    paired = dict(rule,pairs=[[x,y],[a["anchor"],b["anchor"]]])
    assert {tuple(c["landing"]) for c in expand(group,paired)} == set(map(tuple,paired["pairs"]))
    from markush.variable_attachment import scope_diagram
    from base64 import b64decode
    from xml.etree import ElementTree
    svg=ElementTree.fromstring(b64decode(scope_diagram(dict(group,positions=paired))))
    notes="".join(svg.itertext())
    assert "仅允许" in notes and f"{x}、{y}" in notes and "不代表均有实例" in notes
    for pairs in [[[x,x]], [[x]], [[x,y],[x,y]], [[x,a["anchor"]]]]:
        with pytest.raises(ValueError):
            expand(group,dict(rule,pairs=pairs))
    with pytest.raises(ValueError,match="同时占用"):
        expand(group,dict(rule,ends=[dict(e,targets=[x]) for e in (a,b)]))


def test_heteroatom_x_and_stereo_sites_are_not_available_by_default():
    group = formula("Fc1cc([*:3])ncc1")
    view = diagram(group)
    assert all(view["points"][n-1]["element"]=="C" for n in view["ends"][0]["targets"])
    group = dict(formula("F[c:1]1cc([*:19])ccc1"),x_sites=1,atom_choices={"X1":["C","N"]})
    rule = ring_rule(group)
    with pytest.raises(ValueError,match="变化"):
        expand(dict(group,atom_choices={"X1":["C"]}),rule)
    assert not diagram(formula("C[C@H](F)[*:4]"))["ends"]
    assert not diagram(formula("CC(=[*:9])C"))["ends"]
    assert len(expand(formula("FC1CCC([*:7])CC1"),ring_rule(formula("FC1CCC([*:7])CC1"))))==4


@pytest.mark.parametrize("text,sizes", [
    ("Fc1cc([*:3])ncc1", [6]),
    ("C1CCC2([*:71])CCCCC2C1", [6,6]),
    ("O=C1NCc2c([*:8])cccc21", [6]),
    ("C1CC1[*:5]", [3]),
    ("CC([*:9])CC", []),
])
def test_ring_paths_follow_full_bond_cycles_but_only_offer_safe_targets(text,sizes):
    group = formula(text)
    mol = molecule(group["core"])
    view = diagram(group)
    end, = view["ends"]
    assert sorted(map(len,end["ring_paths"])) == sizes
    for path,targets in zip(end["ring_paths"],end["rings"],strict=True):
        assert len(path) == len(set(path))
        assert end["anchor"] in path and end["variable"] not in path
        assert all(mol.GetBondBetweenAtoms(a-1,b-1) for a,b in zip(path,path[1:]+path[:1]))
        assert targets == sorted(set(path).intersection(end["targets"]))
        if "n" in text:
            assert len(targets)==4
            assert any(view["points"][i-1]["element"]=="N" for i in path if i not in targets)


def test_expansion_limit_and_partial_search_cannot_produce_a_false_unique_result(monkeypatch):
    group = formula(LEFT[0].format("[*:6]"+RIGHT[0]))
    rule = ring_rule(group)
    monkeypatch.setattr("markush.variable_attachment.MAX_PLACEMENTS",3)
    with pytest.raises(ValueError,match="超过"):
        expand(group,rule)
    pinned = dict(rule,pairs=[[e["anchor"] for e in rule["ends"]]])
    assert len(expand(group,pinned))==1
    monkeypatch.setattr("markush.position_matching.MAX_EVALUATIONS",2)
    with pytest.raises(ValueError,match="组合过多"):
        catalog(dict(formula=dict(group,positions=pinned),records=records(),history={},protected=[]))


def test_floating_bonds_on_import_never_silently_become_a_fixed_drawing():
    from markush.workspace_formula import inspect_formula
    for filename, data in [
        ("first.smi",b"Fc1ccccc1.[*:2] |m:7:2.3.4|"),
        ("second.mol",b"\n\n\n  0  0  0  0  0  0  0  0  0  0  0 V3000\nM  V30 1 1 1 2 ENDPTS=(2 2 3) ATTACH=ANY\nM  END"),
        ("third.cdxml",b'<CDXML><fragment><n NodeType="VariableAttachment"/></fragment></CDXML>')]:
        with pytest.raises(ValueError,match="可变连接"):
            inspect_formula(filename,data)


def test_two_bridge_ends_and_one_terminal_site_with_out_of_scope_controls():
    # Positions defined independently of the solver. Directional linkers and a direct bond.
    tips = ("c4c({})cccc4F","c4cc({})ccc4F","c4ccc({})cc4F")
    def structure(i,j,k,bridge,terminal):
        return LEFT[i].format(bridge + RIGHT[j].replace("NC","NC"+tips[k].format(terminal)))
    def main(i,j,k):
        return formula(structure(i,j,k,"[*:28]","[*:53]"))
    base = main(0,0,0)
    variants = {main(i,j,k)["core"] for i,j,k in product(range(2),range(3),range(2))}
    assert len(variants)==12
    rule = ring_rule(base)
    assert len(rule["ends"])==3
    accepted = [v for v in expand(base,rule) if v["core"] in variants]
    assert len(accepted)==12
    for i,end in enumerate(rule["ends"]):
        end["targets"]=sorted({case["landing"][i] for case in accepted})
    assert {v["core"] for v in expand(base,rule)}==variants
    inputs = ["ID,SMILES"]
    expected = {}
    for i,j,k,l in product(range(2),range(3),range(2),range(4)):
        key = f"s{i}{j}{k}{l}"
        expected[key] = main(i,j,k)["core"]
        inputs.append(key+","+structure(i,j,k,("","CO","OC","N")[l],"Br"))
    inputs.extend(["outside_one,"+structure(2,0,0,"CO","Br"),
                   "outside_two,"+structure(0,1,2,"OC","Br")])
    rows=import_csv("\n".join(inputs).encode(),retain_unspecified=True)
    assert len({r["key"] for r in rows})==50
    data=dict(records=rows,history={},protected=[])
    assert len(catalog(dict(data,formula=base))["auto"])==4
    trial=catalog(dict(data,formula=dict(base,positions=rule)))
    assert {r["id"] for r in trial["pending"]}=={"outside_one","outside_two"}
    assert set(trial["auto"])==set(expected)
    for r in rows[:-2]:
        key = r["id"]
        assert trial["landings"][trial["auto_landing"][key]]["core"]==expected[key]
        assert rebuild(expected[key],trial["auto"][key])==r["key"]
