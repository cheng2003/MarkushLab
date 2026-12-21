"""Complete-row batch cuts, preserved choices and guarded previews."""
import pytest

from markush.chemistry import import_csv, molecule, normalize_markush_smiles, rebuild, split_linked_r_values
from markush.drawing_batch import extension_sources
from markush.drawing_scratch import job_payload
from markush.linked_topology import linked_r_chain
from markush.stage1_drawing import catalog
from markush.stage1_mutations import combo_key, remap_ports
from test_stage_01 import project_client
from test_stage1_drawing import good, save, setup, start

BASE = "O=C1CCCCN1c1cc({})ccc1Cl"
TAILS = ["OCNC(=O)C", "OCCNC(=O)C", "OCCCNC(=O)CC", "OCCNC(=O)C"]
SITES = "[*:17][*:4][*:33][*:9]"


def csv(tails,base=BASE):
    return ("id,SMILES\n"+"".join(f"M{i},{base.format(v)}\n" for i,v in enumerate(tails))).encode()


def prepare(sites, tails=TAILS, *, before=None, protected=(), base=BASE):
    rows=import_csv(csv(tails,base),retain_unspecified=True)
    formula=dict(core=normalize_markush_smiles(base.format(sites)),x_sites=None,atom_choices=None)
    previous=dict(groups=[before]) if before else None
    return catalog(job_payload(formula,"old" if before else None,False,"",rows,
                               dict(protected=list(protected),history={}),previous=previous)),rows


def terms(trial,plan):
    picks=plan["options_by_id"]
    return {k:a for f in trial["families"] for o in f["options"] for k,a in o["assignments"].items()
            if picks.get(k)==o["key"]}


def request(trial,plan):
    picks=plan["options_by_id"]
    return dict(batches=[dict(strategy=plan["id"],ids=list(picks))],selections=[
        dict(family=f["key"],option=o["key"],ids=ids) for f in trial["families"] for o in f["options"]
        if (ids:=[k for k in f["ids"] if picks.get(k)==o["key"]])])


def find(trial,title):
    return next(p for p in trial["batch_cuts"]["plans"] if title in p["title"])


@pytest.mark.parametrize("sites", ["[*:17][*:4][*:33]", "[*:6][*:12][*:2]"])
def test_short_ring_reopens_conventional_cut_before_propagation(sites):
    short = ["OC2CCC(C3CC3)CC2", "NC2CCC(C3CCC3)CC2"]
    long = ["OC2CCC(OC3CC3)CC2", "NC2CCC(NC3CCC3)CC2"]
    for tails in (short + long, (short + long)[::-1]):
        trial, rows = prepare(sites, tails)
        changed = {r["id"] for r,t in zip(rows,tails) if t in short}
        assert not changed.intersection(trial["auto_ids"])
        assert set(trial["batch_cuts"]["reopened"]) == changed
        plan = find(trial, "保留首环，之后从近端")
        direct = next(p for p in trial["batch_cuts"]["plans"]
                      if p["kind"] == "direct" and "首环" in p["title"])
        selected = terms(trial, direct)
        assert set(selected) == changed
        start, end = linked_r_chain(molecule(trial["core"]))
        for key,parts in selected.items():
            values,_ = split_linked_r_values(parts)
            assert molecule(values[start.near_site]).GetNumHeavyAtoms() == 7
            assert molecule(values[end.near_site]).GetNumHeavyAtoms() == 0
            assert rebuild(trial["core"], parts) == next(r["key"] for r in rows if r["id"] == key)
        assert set(plan["options_by_id"]).isdisjoint(changed)


def test_reopened_cut_preview_save_and_reload_agree(project_client):
    tails = ["OC2CCC(C3CC3)CC2", "NC2CCC(C3CCC3)CC2", "OC2CCC(OC3CC3)CC2", "NC2CCC(NC3CCC3)CC2"]
    client,root,_,path = setup(project_client, csv(tails))
    core = BASE.format("[*:17][*:4][*:33]")
    body, trial = start(client,root,path,core=core)
    chosen = next(p for p in trial["batch_cuts"]["plans"] if p["kind"]=="direct" and "首环" in p["title"])
    picks = request(trial, chosen)
    data = dict(body, **picks, excluded_ids=["M2"])
    preview = good(client.post(path+"/preview",json=data))
    changes = preview["strict"]["drawing_summary"]["cut_changes"]
    assert {r["id"] for r in changes} == {"M0","M1"}
    assert all("单键" not in r["before"] and "单键" in r["after"] for r in changes)
    head = save(client,path,data)
    _, restored = start(client,root,path,head,core)
    assert restored["excluded_ids"]==["M2"]
    selected = {key:combo_key(o["assignments"][key]) for f in restored["families"]
                for o in f["options"] for key in o["suggested_ids"]}
    assert selected == {k:combo_key(v) for k,v in terms(trial,chosen).items()}


def test_zero_edge_origin_constraints_resolve_sibling_ports_without_changing_other_groups():
    from markush.drawing_batch import _contract
    from markush.stage1_candidates import solve_rows
    rows = import_csv(csv(["OCNC(=O)C","OCCNC(=O)C"],"NC(F)({})O"), retain_unspecified=True)
    single = dict(core=normalize_markush_smiles("NC([*:7])([*:11])O"))
    _, pending = solve_rows(single,rows)
    # Deliberately keep the fluorine on the same labelled port, regardless of hit order.
    before = {k:next(o for o in item["options"] if "F[*:7]" in combo_key(o)) for k,item in pending.items()}
    prior = dict(groups=[dict(single,assignments=before)])
    group = dict(core=normalize_markush_smiles("NC([*:7])([*:11][*:18][*:3])O"))
    payload = job_payload(group,"head",False,"",rows,dict(protected=[],history={}),previous=prior)
    trial = catalog(payload)
    plans = trial["batch_cuts"]["plans"]
    assert plans and set(trial["batch_cuts"]["inherited_ids"])==before.keys()
    for plan in plans:
        for k,parts in terms(trial,plan).items():
            assert _contract(parts,linked_r_chain(molecule(group["core"])),single["core"]) == combo_key(before[k])
    assert not catalog({**payload,"extension_sources":[]})["batch_cuts"]["plans"]
    assert not catalog({**payload,"extension_sources":[],"expected_head":None,"pins":[{"label":"pin"}]})["batch_cuts"]["plans"]


def test_contiguous_direct_linkers_require_explicit_choice_and_rejoin():
    from markush.drawing_batch import _contract
    tails = ["C2CCCCC2","C2CCOCC2"]
    trial,rows = prepare("[*:17][*:4][*:33]",tails)
    direct = next(p for p in trial["batch_cuts"]["plans"] if p["kind"]=="direct")
    assert not trial["auto"] and set(terms(trial,direct))=={"M0","M1"}
    base,_ = prepare("[*:17]",tails)
    for row in rows:
        key = row["id"]
        parts = terms(trial,direct)[key]
        assert rebuild(trial["core"],parts)==row["key"]
        assert _contract(parts,linked_r_chain(molecule(trial["core"])),base["core"]) == combo_key(base["auto"][key])


def test_retained_ring_and_multiple_missing_segments_keep_original_end():
    tails = ["OC2CCC(C3CC3)CC2", "NC2CCC(C3CCC3)CC2"]
    trial, rows = prepare(SITES,tails)
    plan = next(p for p in trial["batch_cuts"]["plans"] if p["kind"]=="direct" and "首环" in p["title"])
    for row,n in zip(rows,[3,4]):
        parts = terms(trial,plan)[row["id"]]
        values,_ = split_linked_r_values(parts)
        assert [molecule(values[s]).GetNumHeavyAtoms() for s in ("R17","R4","R33","R9")] == [7,0,0,n]
        assert rebuild(trial["core"],parts)==row["key"]


@pytest.mark.parametrize("sites",[SITES,"[*:5][*:21][*:8][*:36]"])
def test_whole_chain_role_assignment_uses_actual_fragments_and_each_rows_own_option(sites):
    trial,rows=prepare(sites)
    plan=find(trial,"从近端逐段切分")
    edges=linked_r_chain(molecule(trial["core"]))
    labels=[e.near_site for e in edges]+[edges[-1].far_site]
    result=terms(trial,plan)
    assert len(result)==4
    for row,length in zip(rows,[1,2,3,2]):
        parts=result[row["id"]]
        assert rebuild(trial["core"],parts)==row["key"]
        values,_=split_linked_r_values(parts)
        atoms=["".join(sorted(a.GetSymbol() for a in molecule(values[s]).GetAtoms() if a.GetAtomicNum()))
               for s in labels]
        assert atoms==["O","C"*length,"N","C"*(1+(2 if length==3 else 1))+"O"]
    flipped,_=prepare(sites,list(reversed(TAILS)),protected=["M2"])
    again=terms(flipped,find(flipped,"从近端逐段切分"))
    assert set(again)=={"M0","M1","M3"}
    assert all(combo_key(again[f"M{i}"])==combo_key(result[f"M{3-i}"]) for i in [0,1,3])


def test_extension_by_two_variables_preserves_prefix_even_if_internal_ports_move():
    two,_=prepare("[*:17][*:4]")
    old=terms(two,next(p for p in two["position_choices"] if p["id"]=="after_unit_1"))
    before=dict(core=two["core"], assignments=old)
    trial,rows=prepare("[*:17][*:4][*:1][*:9]",before=before)
    result=terms(trial,find(trial,"从近端逐段切分"))
    assert len(result)==len(trial["batch_cuts"]["inherited_ids"])==len(rows)
    for key,parts in result.items():
        assert split_linked_r_values(parts)[0]["R17"]==split_linked_r_values(remap_ports(old[key],{1:2}))[0]["R17"]
    changed=dict(core=trial["core"].replace("Cl","Br"))
    assert not extension_sources(changed,[before])
    assert not extension_sources(dict(core=trial["core"]),[{**before,"combinations":[]}])
    assert not extension_sources(dict(core=trial["core"]),[{**before,"atom_choices":{"X1":["N"]}}])


def test_new_branch_must_join_back_to_the_previous_assignment():
    tails=["N(C)Cc2ccc(Cl)cc2","N(CC)Cc2ccc(F)cc2","N(CCC)Cc2ccccc2"]
    two,_=prepare("[*:7][*:4]",tails)
    old=terms(two,next(p for p in two["position_choices"] if p["id"]=="after_unit_1"))
    trial,rows=prepare("[*:7]([*:4])[*:9]",tails,before=dict(core=two["core"],assignments=old))
    assert len(trial["batch_cuts"]["inherited_ids"])==3
    for plan in trial["batch_cuts"]["plans"]:
        for key,parts in terms(trial,plan).items():
            assert split_linked_r_values(parts)[0]["R4"]==split_linked_r_values(old[key])[0]["R4"]
    assert any(len(terms(trial,p))==len(rows) for p in trial["batch_cuts"]["plans"])


def test_unverified_origin_cannot_be_selected_by_either_two_site_shortcut():
    base,_ = prepare("[*:17]")
    before = dict(core=base["core"], assignments={**base["auto"], "M0":base["auto"]["M1"]})
    split,_ = prepare("[*:17][*:4]",before=before)
    assert split["position_choices"]
    for plan in [*split["position_choices"], *split["batch_cuts"]["plans"]]:
        assert "M0" not in plan["options_by_id"]
    assert any("M0" in f["ids"] for f in split["families"])


def test_adding_a_second_independent_side_preserves_the_first_side():
    tails=["OCC","OCCC","OCCF"]
    rows=import_csv(csv(tails,"Fc1nc({})ccc1NCC"),retain_unspecified=True)
    old=dict(core=normalize_markush_smiles("Fc1nc([*:3][*:9])ccc1[*:8]"))
    trial=catalog(dict(formula=old,records=rows,protected=[],history={}))
    first=next(p for p in trial["position_choices"] if p["id"]=="after_unit_1")
    previous=dict(**old,assignments=terms(trial,first))
    graph=dict(core=normalize_markush_smiles("Fc1nc([*:3][*:9])ccc1[*:8][*:12]"))
    both=catalog(dict(formula=graph,records=rows,protected=[],history={}))
    assert any(len(terms(both,p))==3 for p in both["batch_cuts"]["plans"])
    edited=catalog(dict(formula=graph,records=rows,protected=[],history={},
                        extension_sources=extension_sources(graph,[previous])))
    assert len(edited["batch_cuts"]["inherited_ids"])==3
    assert any(len(terms(edited,p))==3 for p in edited["batch_cuts"]["plans"])
    for plan in edited["batch_cuts"]["plans"]:
        for key,parts in terms(edited,plan).items():
            values,_=split_linked_r_values(parts)
            old_values,_=split_linked_r_values(previous["assignments"][key])
            assert old_values.items()<=values.items()


def test_distinct_tied_branches_do_not_depend_on_enumeration_order():
    tails=["Nc2ccc(S(=O)(=O)c3ccc(OC)c(OC)c3)cc2"]*2
    fork,_=prepare("[*:17][*:4][*:33]",tails)
    assert find(fork,"保留首环，之后从近端")
    assert not any("保留首环，之后从末端" in p["title"] for p in fork["batch_cuts"]["plans"])


def test_partial_choice_and_reopen_preserve_origin_but_do_not_create_teaching(project_client):
    client,root,_,path=setup(project_client,csv(TAILS))
    core=BASE.format(SITES)
    body,trial=start(client,root,path,core=core)
    plan=find(trial,"从近端逐段切分")
    picks={**plan,"options_by_id":{k:o for k,o in plan["options_by_id"].items() if k!="M2"}}
    choices=request(trial,picks)
    data={**body,**choices,"excluded_ids":["M2"]}
    invalid=[dict(strategy=plan["id"],ids=["M2"])]
    for bad in [invalid,choices["batches"]*2,[dict(strategy="bad",ids=["M1"])]]:
        assert client.post(path+"/preview",json={**data,"batches":bad}).status_code==409
    draft={**body,"batches":choices["batches"],"excluded_ids":["M2"],"previous_token":None}
    good(client.post(path+"/draft",json=draft))
    assert good(client.get(path+"/draft"))["draft"]["batches"]==draft["batches"]
    sample=dict(**body,identifier="M1",options=[picks["options_by_id"]["M1"]])
    illustration=next(iter(good(client.post(path+"/illustrate",json=sample)).values()))
    assert illustration["image"].startswith("data:image/png;base64,") and len(illustration["legend"])==4
    assert client.post(path+"/illustrate",json={**sample,"options":["bad"]}).status_code==409
    head=save(client,path,data)
    assert client.post(path+"/illustrate",json=sample).status_code==409
    _,again=start(client,root,path,head,core)
    assert set(again["previous_batch_ids"])==set(again["undoable_ids"])=={"M0","M1","M3"}
    assert again["excluded_ids"]==["M2"] and not again["batch_cuts"]["plans"]


def test_search_limit_and_protected_rows_cannot_enter_a_plan():
    trial,_=prepare("[*:17][*:4][*:33]",TAILS+["C"*14,"OCC"],protected=["M0"])
    assert "M4" in {p["id"] for p in trial["pending"] if p["code"]=="search_limited"}
    for plan in trial["batch_cuts"]["plans"]:
        assert not {"M0","M4"}.intersection(plan["options_by_id"])


@pytest.mark.parametrize("kind",["direct","hydrogen"])
def test_extend_short_terminal_segments_requires_explicit_decision_and_roundtrips(project_client,kind):
    tails=["CC2CCN(C)CC2","NC2CCN(C)CC2","NC2CCN(CC)CC2","NC2CCN(CCC)CC2"]
    client,root,_,path=setup(project_client,csv(tails))
    body,two=start(client,root,path,core=BASE.format("[*:7][*:4]"))
    first=next(p for p in two["position_choices"] if p["id"]=="after_first_ring")
    head=save(client,path,{**body,"selections":request(two,first)["selections"]})
    core=BASE.format("[*:7][*:4][*:9]")
    body,trial=start(client,root,path,head,core)
    assert not trial["auto_ids"]
    plans=trial["batch_cuts"]["plans"]
    main=request(trial,find(trial,"第一段归"))
    assert set(main["batches"][0]["ids"])=={"M2","M3"}
    for candidate in ("direct","hydrogen"):
        assert set(next(p for p in plans if p["kind"]==candidate)["options_by_id"])=={"M0","M1"}
    extra=request(trial,next(p for p in plans if p["kind"]==kind))
    picks={k:main[k]+extra[k] for k in main}
    selected={key:combo_key(o["assignments"][key]) for f in trial["families"] for o in f["options"]
              for p in picks["selections"] if p["family"]==f["key"] and p["option"]==o["key"] for key in p["ids"]}
    head=save(client,path,{**body,**picks})
    _,again=start(client,root,path,head,core)
    restored={key:combo_key(o["assignments"][key]) for f in again["families"] for o in f["options"]
              for key in o["suggested_ids"]}
    assert selected==restored and len(restored)==4
