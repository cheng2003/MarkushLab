from tests.support.stage1_test_actions import core_edit
"""Regression coverage for multiple independent linked-R components."""

from markush.chemistry import decompose, molecule, rebuild
from markush.linked_r_batch import linked_r_chain, linked_r_graph
from markush.linked_r_graph import graph_split_plan, update_linked_graph
from tests.support.stage_01 import project_client, save_rules
from tests.support.workflow import good, wait_job


OLD_CORE = "Fc1nc([*:3])ccc1[*:8]"
TWO_COMPONENT_CORE = "Fc1nc([*:3][*:9])ccc1[*:8][*:12]"
ASSIGNMENTS = {
    "A": ["CO[*:3]", "CN[*:8]"],
    "B": ["CS[*:3]", "CN[*:8]"],
}


def _records(assignments=ASSIGNMENTS):
    return [{"id": identifier, "key": rebuild(OLD_CORE, parts), "problems": []}
            for identifier, parts in assignments.items()]


def test_two_independent_linked_components_are_detected():
    graph = linked_r_graph(molecule(TWO_COMPONENT_CORE))

    assert graph is not None
    assert not linked_r_chain(molecule(TWO_COMPONENT_CORE))
    assert len(graph.components) == 2
    assert all(component.edges and component.closure is None for component in graph.components)


def test_multiple_cycles_preserve_the_source_when_ring_bonds_are_missing():
    old_core = "Oc1ccc([*:14])cc1"
    multi_cycle_core = "Oc1ccc([*:14]23[*:22]([*:31]2)[*:42]3)cc1"
    rows = [{"id": "A", "key": rebuild(old_core, ["CO[*:14]"]), "problems": []}]

    result = decompose(rows, multi_cycle_core)

    assert result["groups"] == []
    assert [item["id"] for item in result["pending"]] == ["A"]
    assert "环键" in result["pending"][0]["reason"]
    assert result["pending"][0]["fragments"] == ["CO[*:14]"]


def test_extra_allowed_combinations_keep_their_own_product_without_becoming_inputs():
    # Only A is in the batch. A dependent claim allows B alone. C needs a manual decision.
    a, b = ASSIGNMENTS.values()
    c = ["CCO[*:3]", "CN[*:8]"]
    before = {"name": "G", "core": OLD_CORE, "assignments": {"A": a}, "combinations": [a, b, c]}
    group = {**before, "core": TWO_COMPONENT_CORE, "combinations": [a, b, c]}
    claims = [{"id": "C1"}, {"id": "C2", "combinations": {"G": [b]}}]
    update_linked_graph(group, _records({"A": a}), before, linked_r_graph(molecule(group["core"])), claims)

    first, extra, unresolved = group["combinations"]
    assert group["assignments"] == {"A": first}
    assert rebuild(group["core"], first) == rebuild(OLD_CORE, a)
    assert rebuild(group["core"], extra) == rebuild(OLD_CORE, b)
    assert claims[1]["combinations"]["G"] == [extra]
    assert unresolved == c


def test_unique_two_component_split_only_returns_whole_verified_assignments():
    records = _records()
    group = {"name": "series", "core": TWO_COMPONENT_CORE,
             "assignments": {row["id"]: ASSIGNMENTS[row["id"]] for row in records}}
    graph = linked_r_graph(molecule(TWO_COMPONENT_CORE))

    plan = graph_split_plan(group, records, graph)

    assert set(plan["assignments"]) == {"A", "B"}
    assert not plan["pending_groups"]
    for row in records:
        assert rebuild(TWO_COMPONENT_CORE, plan["assignments"][row["id"]]) == row["key"]


def test_three_segments_preserve_an_unrelated_site_and_reject_a_wrong_input():
    old = "Fc1c([*:3])c([*:8])nc([*:7])c1[*:21]"
    core = "Fc1c([*:3][*:9])c([*:8][*:12])nc([*:7][*:11])c1[*:21]"
    parts = ["Cl[*:21]", "CS[*:7]", "CO[*:3]", "CN[*:8]"]
    key = rebuild(old, parts)
    records = [{"id": "A", "key": key, "problems": []},
               {"id": "B", "key": rebuild(old, ["Br[*:21]", *parts[1:]]), "problems": []}]
    group = {"name": "series", "core": core, "assignments": {"A": parts, "B": parts}}
    plan = graph_split_plan(group, records, linked_r_graph(molecule(core)))

    assert set(plan["assignments"]) == {"A"}
    resolved = plan["assignments"]["A"]
    assert len(resolved) == 7 and "Cl[*:21]" in resolved
    assert rebuild(core, resolved) == key
    issue, = plan["pending_groups"]
    assert issue["ids"] == ["B"] and not issue["cuts"]
    assert "partial_assignments" not in plan


def test_ambiguous_component_isolated_and_review_cut_completes_record():
    assignments = {"A": ["CCO[*:3]", "CN[*:8]"]}
    records = _records(assignments)
    group = {"name": "series", "core": TWO_COMPONENT_CORE, "assignments": assignments}
    graph = linked_r_graph(molecule(TWO_COMPONENT_CORE))

    first = graph_split_plan(group, records, graph)

    assert first["pending_groups"]
    pending = first["pending_groups"][0]
    assert set(pending["sites"]) == {"R3", "R9"}
    assert pending["cuts"]
    reviewed = graph_split_plan(group, records, graph, review_cut=tuple(pending["cuts"][0]))
    assert set(reviewed["assignments"]) == {"A"}
    assert rebuild(TWO_COMPONENT_CORE, reviewed["assignments"]["A"]) == records[0]["key"]


def test_two_ambiguous_components_require_sequential_confirmation():
    assignments = {"A": ["CCO[*:3]", "CCO[*:8]"]}
    records = _records(assignments)
    group = {"name": "series", "core": TWO_COMPONENT_CORE, "assignments": assignments}
    graph = linked_r_graph(molecule(TWO_COMPONENT_CORE))

    first = graph_split_plan(group, records, graph)
    pending_first = first["pending_groups"][0]
    assert set(pending_first["sites"]) == {"R3", "R9"}
    first_review = graph_split_plan(group, records, graph, review_cut=tuple(pending_first["cuts"][0]))
    assert "A" not in first_review["assignments"]
    assert "A" in first_review["partial_assignments"]
    partial_group = {**group, "assignments": first_review["partial_assignments"]}

    second = graph_split_plan(partial_group, records, graph)
    pending_second = second["pending_groups"][0]
    assert set(pending_second["sites"]) == {"R8", "R12"}
    final = graph_split_plan(partial_group, records, graph,
                             review_cut=tuple(pending_second["cuts"][0]))
    assert set(final["assignments"]) == {"A"}
    assert rebuild(TWO_COMPONENT_CORE, final["assignments"]["A"]) == records[0]["key"]


def test_core_edit_migrates_combinations_and_keeps_input_trace(project_client):
    client, project = project_client
    layout = good(client.get("/api/structure/linked-r", params={"smiles": TWO_COMPONENT_CORE}))
    assert layout["graph"] and layout["chain"] == []
    assert layout["components"] == [["R3", "R9"], ["R8", "R12"]]
    csv = "id,SMILES\n" + "\n".join(f"{row['id']},{row['key']}" for row in _records())
    batch = good(client.post(project + "/imports", files={"file": ("linked-components.csv", csv.encode())}))["batch_id"]
    revision_id, result = save_rules(client, project, batch, [{
        "name": "series", "core": OLD_CORE, "assignments": ASSIGNMENTS,
        "combinations": [ASSIGNMENTS["A"], ASSIGNMENTS["B"]],
    }])
    assert result["exact"]

    edited = good(core_edit(client, f"{project}/revisions/{revision_id}/core", json={
        "group": "series", "replacement": TWO_COMPONENT_CORE,
    }))
    outcome = wait_job(client, project, edited["job_id"])
    path = f"{project}/revisions/{edited['revision_id']}"
    rules = good(client.get(path))["revision"]["data"]["groups"][0]

    assert outcome["exact"]
    assert rules["combinations"] == list(rules["assignments"].values())
    for row in _records():
        assert rebuild(rules["core"], rules["assignments"][row["id"]]) == row["key"]
    assert good(client.get(f"{path}/input-traces/2"))["assignments"]
    assert good(client.get(f"{path}/input-traces/3"))["assignments"]


def test_invalid_review_cut_cannot_be_applied_to_either_component(project_client):
    client, project = project_client
    csv = "id,SMILES\n" + "\n".join(f"{row['id']},{row['key']}" for row in _records())
    batch = good(client.post(project + "/imports", files={"file": ("linked-components.csv", csv.encode())}))["batch_id"]
    revision_id, _ = save_rules(client, project, batch, [{
        "name": "series", "core": TWO_COMPONENT_CORE, "assignments": ASSIGNMENTS,
    }])

    result = good(client.post(f"{project}/revisions/{revision_id}/linked-r-splits", json={
        "group": "series", "review_cut": ["C", "N"],
    }))

    assert not result["assignments"]
