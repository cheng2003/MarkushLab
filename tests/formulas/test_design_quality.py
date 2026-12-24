"""Synthetic controls for drawing effort, incomplete alignment, and atom-index stability."""
from types import SimpleNamespace

from rdkit import Chem

from markush import workspace_compare as compare
from markush.fragment_quality import fragment_profile
from markush.workspace_design import rank_option


def test_counts_keep_stereo_sites_and_direction_but_not_duplicate_traversals():
    terms = ["[*:3]CO[*:4]", "[*:4]OC[*:3]", "[*:3]OC[*:4]", "R7=C[*:1]", "R8=C[*:1]",
             "F[C@H](C)[*:2]", "F[C@@H](C)[*:2]", "[H][*:1]", "[*:9]", "X1=N", "R2=[*:2][*:3]"]
    info = fragment_profile({str(i):[term] for i,term in enumerate(terms)})
    assert info == dict(rows=11,occurrences=7,distinct=6,multi_end=2,largest=3,max_per_site=2,total_atoms=12)


def test_effort_never_trumps_ownership_or_reconstruction():
    item = dict(verified=["a","b"],matched=["a","b"],unresolved=[],rings=1,
                fixed=5,variables=2,group={},fragments=fragment_profile({"a":["CC[*:2]"]}))
    easier = dict(item,fragments=fragment_profile({"a":["C[*:2]"]}))
    pending = dict(easier,matched=["a"])
    partial = dict(pending,verified=["a"])
    assert rank_option(easier,2)<rank_option(item,2)<rank_option(pending,2)<rank_option(partial,2)


def test_canceled_search_rechecks_all_members_and_keeps_mapping_for_preview(monkeypatch):
    calls = []
    def interrupted(mols, params):
        calls.append(True)
        return SimpleNamespace(canceled=True, queryMol=Chem.MolFromSmarts("[#6]-[#6]"))
    monkeypatch.setattr(compare.rdFMCS,"FindMCS",interrupted)
    compare._matches.cache_clear()
    try:
        keys = ("CCCO","CCCCl","CCCF")
        rows = [dict(id=str(i),line=i,key=s,problems=[]) for i,s in enumerate(keys,1)]
        selection = compare.Selection(lines=[1,2,3],expected_head=None)
        scene,_,maps = compare.align(rows,selection)
        assert scene["partial"] and "局部" in scene["message"] and all(len(m)==2 for m in maps)
        assert scene["basis"]==compare.align(rows,selection,False)[0]["basis"] and len(calls)==1
        rows[-1]["key"]="N"
        scene,_,maps = compare.align(rows,selection,False)
        assert not any(maps) and scene["partial"] and len(calls)==3
        for row,key in zip(rows,("Fc1ccccc1","Clc1ccccc1","Brc1ccccc1")):
            row["key"]=key
        scene,_,maps = compare.align(rows,selection,False)
        assert all(len(m)==6 for m in maps) and scene["partial"]
    finally:
        compare._matches.cache_clear()
