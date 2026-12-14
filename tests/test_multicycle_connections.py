"""Synthetic regression checks for bounded multi-cycle linked-R splitting."""

import re

import pytest
from rdkit import Chem

from markush.chemistry import identity, molecule, rebuild
from markush.linked_r_batch import linked_r_graph
from markush.linked_r_graph import graph_split_plan


OLD_CORE = "Oc1ccc([*:14])cc1"
TOPOLOGIES = [
    pytest.param(
        "Oc1ccc([*:14]23[*:22][*:31]2[*:42][*:53]3)cc1",
        "fused",
        id="fused-bicyclic",
    ),
    pytest.param(
        "Oc1ccc([*:14]2[*:22][*:31]23[*:42][*:53]3)cc1",
        "spiro",
        id="spiro-bicyclic",
    ),
    pytest.param(
        "Oc1ccc([*:14]2[*:22]3[*:31][*:42]2[*:53][*:64]3)cc1",
        "bridged",
        id="bridged-bicyclic",
    ),
]


def _carbonized_input_and_root_fragment(core_text):
    """Turn each drawn variable atom into carbon, then cut off the phenol core."""
    template = molecule(core_text)
    assert template is not None
    root = next(atom for atom in template.GetAtoms()
                if atom.GetAtomicNum() == 0 and atom.GetAtomMapNum() == 14)
    scaffold = next(atom for atom in root.GetNeighbors() if atom.GetAtomicNum() != 0)
    bond = template.GetBondBetweenAtoms(root.GetIdx(), scaffold.GetIdx())
    actual = Chem.MolFromSmiles(re.sub(r"\[\*:\d+\]", "C", core_text))
    assert actual is not None
    cut = Chem.FragmentOnBonds(actual, [bond.GetIdx()], dummyLabels=[(14, 14)])
    for atom in list(cut.GetAtoms())[actual.GetNumAtoms():]:
        atom.SetAtomMapNum(14)
    fragments = Chem.GetMolFrags(cut, asMols=True, sanitizeFrags=True)
    # The phenol component contains oxygen; the detached cyclic component does not.
    for fragment in fragments:
        if not any(atom.GetAtomicNum() == 8 for atom in fragment.GetAtoms()):
            port, = [atom for atom in fragment.GetAtoms()
                     if atom.GetAtomicNum() == 0 and atom.GetAtomMapNum() == 14]
            port.SetAtomMapNum(14)
            rooted = Chem.MolToSmiles(fragment)
            break
    else:
        raise AssertionError("could not isolate the R fragment")
    return identity(actual), rooted


@pytest.mark.parametrize(("core", "topology"), TOPOLOGIES)
def test_bicyclic_topologies_split_only_with_review_and_rebuild_exactly(core, topology):
    actual_key, rooted_fragment = _carbonized_input_and_root_fragment(core)
    graph = linked_r_graph(molecule(core))
    assert graph is not None, topology
    group = {"name": topology, "core": core, "assignments": {"ring": [rooted_fragment]}}
    records = [{"id": "ring", "key": actual_key, "problems": []}]

    initial = graph_split_plan(group, records, graph)
    if initial["pending_groups"]:
        issue, = initial["pending_groups"]
        cuts = issue["cuts"]
        assert cuts, issue["reason"]
        if len(cuts) > 1:
            assert "ring" not in initial["assignments"]
        for cut in cuts:
            reviewed = graph_split_plan(group, records, graph, review_cut=cut)
            assert "ring" in reviewed["assignments"]
            assert rebuild(core, reviewed["assignments"]["ring"]) == actual_key
    else:
        assert "ring" in initial["assignments"]
        assert rebuild(core, initial["assignments"]["ring"]) == actual_key


@pytest.mark.parametrize(("core", "topology"), TOPOLOGIES)
def test_bicyclic_topologies_leave_acyclic_input_pending(core, topology):
    graph = linked_r_graph(molecule(core))
    assert graph is not None, topology
    parts = ["CC[*:14]"]
    records = [{"id": "acyclic", "key": rebuild(OLD_CORE, parts), "problems": []}]
    group = {"name": topology, "core": core, "assignments": {"acyclic": parts}}

    plan = graph_split_plan(group, records, graph)

    assert "acyclic" not in plan["assignments"]
    assert any("acyclic" in item["ids"] for item in plan["pending_groups"])


def test_multicycle_search_limit_retains_the_original_fragment(monkeypatch):
    monkeypatch.setattr("markush.linked_r_graph.MAX_GRAPH_STATES", 1)
    core = "Oc1ccc([*:14]2[*:22]3[*:31][*:42]2[*:53][*:64]3)cc1"
    key, fragment = _carbonized_input_and_root_fragment(core)
    group = {"name": "bridge", "core": core, "assignments": {"ring": [fragment]}}
    records = [{"id": "ring", "key": key, "problems": []}]

    plan = graph_split_plan(group, records, linked_r_graph(molecule(core)))

    assert not plan["assignments"]
    pending, = plan["pending_groups"]
    assert "搜索上限" in pending["reason"]
    assert pending["original"] == fragment and pending["ids"] == ["ring"]
    assert not pending["cuts"] and group["assignments"]["ring"] == [fragment]
