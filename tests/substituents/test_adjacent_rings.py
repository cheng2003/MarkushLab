"""Synthetic joint rings. The expected scaffold ends come from the inputs, not the matcher."""
from copy import deepcopy
from io import BytesIO
from zipfile import ZipFile

import pytest
from rdkit import Chem

from markush.adjacent_rings import adjacent_pair, symmetric_pair
from markush.chemistry import identity, import_csv, molecule, normalize_markush_smiles
from markush.joint_values import display_review, source_ring
from markush.site_equivalence import exchange_targets
from markush.stage1_drawing import catalog
from markush.workspace_proposals import evaluate
from tests.support.review_examples import ADJACENT, series, table
from tests.support.drawing_review_probes import projection, reverse, trial_for
from tests.support.feedback_followup import read_joint_object
from tests.support.variable_attachment import ring_rule
from tests.support.workspace_review import apply, save_first
from tests.support.workspace_v2 import lab, post


VALUES = series("adjacent")[1]
INDEPENDENT = "NC(C)C(Cl)C#N"
SYMMETRIC = "NC([*:6])C([*:7])N"
EITHER = ["NC1C(N)CCO1", "NC1C(N)OCC1", "NC1C(N)CCC1"]


def check_figure(figure, expected, *, symmetric=False, size=5):
    cuts = {a.GetAtomMapNum(): a.GetNeighbors()[0].GetIdx()
            for a in figure.GetAtoms() if not a.GetAtomicNum()}
    assert set(cuts) == {1, 2} and cuts[1] != cuts[2]
    edge = figure.GetBondBetweenAtoms(cuts[1], cuts[2])
    assert edge and edge.IsInRingSize(size)
    # R6 faces amino and R7 faces nitrile. Deliberately ignore the product's
    # 'outside' metadata, so a consistent but reversed map would fail here.
    rest = "N[*:1].N[*:2]" if symmetric else "N[*:1].N#C[*:2]"
    rebuilt = Chem.molzip(Chem.CombineMols(figure, molecule(rest)))
    Chem.SanitizeMol(rebuilt)
    assert identity(rebuilt) == identity(molecule(expected))


def trial_ring(trial, key):
    term, = trial["auto"][key]
    return trial.get("stereo_rings", {}).get(key, {}).get(term) or trial["rings"][term]


def test_adjacent_trial_is_independent_of_input_order_and_stereo_of_first_row():
    for inputs in (VALUES, [reverse(s) for s in reversed(VALUES)]):
        group, rows, trial = trial_for(ADJACENT, inputs)
        assert not trial["families"] and not trial["pending"]
        _, auto, pending = evaluate(group, rows)
        assert not pending and auto == trial["auto"]
        drawings = set()
        for row in rows:
            key = row["id"]
            ring = trial_ring(trial, key)
            assert ring["kind"] == "adjacent" and not ring["reversible"]
            assert ring["slots"] == ["R6", "R7"] and ring["bond"] == "SINGLE"
            assert len(ring["configurations"]) == (2 if "@" in row["raw"] else 0)
            check_figure(molecule(ring["figure"]), row["raw"])
            drawings.add(ring["figure"])
            source = projection(group, row, auto[key])["R6", "R7"]
            mol = molecule(row["raw"])
            _, a, b, _, _ = mol.GetSubstructMatch(molecule("NCCC#N"))
            assert source["attachment_by_slot"] == {"R6": a, "R7": b}
            assert not set(source["atom_indices"]) & {a, b}
            assert not exchange_targets(group, auto[key], include_closures=True)
        assert len(drawings) == 5


@pytest.mark.parametrize("core,original,size,bond", [
    (ADJACENT, "NC1C(C#N)O1", 3, "SINGLE"),
    (ADJACENT, "NC1C(C#N)C(C)CO1", 5, "SINGLE"),
    (ADJACENT, "NC1C(C#N)C(C2CC2)CO1", 5, "SINGLE"),
    ("NC([*:6])=C([*:7])C#N", "NC1=C(C#N)CCO1", 5, "DOUBLE"),
])
def test_real_edge_and_side_branches_survive(core, original, size, bond):
    _, _, trial = trial_for(core, [original])
    ring = trial_ring(trial, "001")
    assert ring["bond"] == bond
    check_figure(molecule(ring["figure"]), original, size=size)


def test_remote_stereo_does_not_trigger_full_cip_for_unmarked_anchors(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("unmarked anchor configuration does not need whole-product CIP labels")

    monkeypatch.setattr(Chem, "FindMolChiralCenters", unexpected)
    for original in ("NC1C(C#N)[C@H](C)CO1", "NC1C(C#N)[C@@H](C)CO1"):
        _, _, trial = trial_for(ADJACENT, [original])
        ring = trial_ring(trial, "001")
        assert ring["configurations"] == []
        check_figure(molecule(ring["figure"]), original)


def test_other_topologies_do_not_become_adjacent():
    for core, term in [
        (series("same")[0], "[*:4]CC[*:5]"),
        (series("nonadjacent")[0], "[*:6]CCO[*:7]"),
        (ADJACENT, "[*:6]C.C[*:7]"),
        (ADJACENT, "[*:6]CC([*:8])O[*:7]"),
        (ADJACENT, "[*:6]C1CC1O[*:7]"),
        (ADJACENT, "[*:6]=CCO[*:7]"),
        (ADJACENT, "[*:6][*:7]"),
    ]:
        assert not adjacent_pair(molecule(core), term)
    for core, values in (series("nonadjacent"), (ADJACENT, ["NC1C(C#N)C2CC2O1"])):
        _, _, trial = trial_for(core, values)
        assert trial["auto"] and not trial["rings"]
    _, _, trial = trial_for(*series("same"))
    assert len(trial["rings"]) == 2 and all("anchor" in r for r in trial["rings"].values())


def test_scaffold_reversal_does_not_authorize_other_allocations():
    group, rows, result = trial_for(SYMMETRIC, EITHER + ["NC(F)C(Cl)N"])
    assert set(result["auto"]) == {"001", "002", "003"}
    assert [f["ids"] for f in result["families"]] == [["004"]]
    _, auto, pending = evaluate(group, rows)
    assert auto == result["auto"] and set(pending) == {"004"}
    for key in auto:
        check_figure(molecule(trial_ring(result, key)["figure"]), EITHER[int(key)-1], symmetric=True)
    assert auto["001"] == auto["002"]
    source = projection(group, rows[2], auto["003"])["R6", "R7"]
    assert set(source["attachment_atoms"]) == {1, 2} and "attachment_by_slot" not in source
    core = molecule(group["core"])
    pair = adjacent_pair(core, auto["001"][0])
    assert symmetric_pair(group, core, pair)
    for constraint in (dict(pins=[dict(core=group["core"], atoms=[pair[0][1]])]),
                       dict(sub_definitions=[{"site": 6}]), dict(combinations=[]),
                       dict(attachment={"landing": [1, 2]})):
        restricted = dict(group, **constraint)
        assert not symmetric_pair(restricted, core, pair)
        assert not exchange_targets(restricted, auto["001"], include_closures=True)


def test_position_search_uses_the_actual_landing_and_preserves_fused_edge():
    core = "Nc1c([*:6])c([*:7])ccc1Cl"
    group, rows, _ = trial_for(core, ["Nc1c2c(ccc1Cl)CCO2"])
    result = catalog(dict(formula=dict(group, positions=ring_rule(group)), records=rows, history={}, protected=[]))
    ring = trial_ring(result, "001")
    assert ring["bond"] == "AROMATIC"
    figure = molecule(ring["figure"])
    assert figure.GetRingInfo().AtomRings()
    assert result["landings"][result["auto_landing"]["001"]]["core"] == group["core"]


def test_unproved_row_does_not_publish_another_rows_ring(monkeypatch):
    from markush import site_equivalence
    original = site_equivalence._projection
    monkeypatch.setattr(site_equivalence, "_projection",
                        lambda row, *args: None if row["id"] == "001" else original(row, *args))
    _, _, result = trial_for(ADJACENT, VALUES[:2])
    assert list(result["auto"]) == ["002"]
    assert [r["id"] for r in result["pending"]] == ["001"]
    assert "相邻环" in result["pending"][0]["reason"]
    group = dict(core=ADJACENT, assignments=result["auto"])
    term, = result["auto"]["002"]
    assert not source_ring(molecule(ADJACENT), term, group, {}, "002", alignment="ambiguous")
    with pytest.raises(ValueError, match="构型"):
        source_ring(molecule(ADJACENT), term, group, {}, "002", expected=identity(molecule(VALUES[0])))


def objects(response):
    assert response.status_code == 200, response.text[:300]
    with ZipFile(BytesIO(response.content)) as doc:
        return [doc.read(name) for name in doc.namelist() if name.endswith(".bin")]


@pytest.mark.parametrize("inputs,keys,counts", [
    (VALUES[:3], ["0/R6+R7"], [3]),
    ([INDEPENDENT], ["0/R6", "0/R7"], [1, 1]),
    (VALUES[:3] + [INDEPENDENT], ["0/R6", "0/R7", "0/R6+R7"], [1, 1, 3]),
    (VALUES + [reverse(VALUES[3])], ["0/R6+R7"], [5]),
])
def test_review_and_word_round_trip_by_visible_endpoints(lab, inputs, keys, counts):
    client, root, _ = lab
    path = save_first(client, root, table(inputs), ADJACENT) + "/workspace/"
    review = client.get(path + "variables").json()
    columns = review["variables"]
    assert [c["key"] for c in columns] == keys
    assert [len(c["values"]) for c in columns] == counts
    for row, original in zip(review["rows"], inputs, strict=True):
        assert row["rebuilt"] and not row.get("swaps")
        assert bool(row.get("stereo_only")) == ("@" not in original)
        assert list(row["cells"]) == (keys[:2] if original == INDEPENDENT else ["0/R6+R7"])
    manuscript = client.get(path + "manuscript").json()
    assert [c["key"] for c in manuscript["variables"]] == ["0/R6", "0/R7"]
    if "0/R6+R7" in keys:
        assert [c["key"] for c in manuscript["actual_columns"]] == keys
        assert [v["ring"] for v in manuscript["actual_columns"][-1]["values"]] == [
            v["ring"] for v in columns[-1]["values"]]
    for actual in (True, False):
        bins = objects(client.post(path+"variables/word", json=dict(
            digest=review["digest"], variables=keys, actual=actual, editable=True)))
        assert len(bins) == sum(counts)
        if "0/R6+R7" not in keys:
            continue
        for data, value in zip(bins[-counts[-1]:], columns[-1]["values"], strict=True):
            figure = read_joint_object(data, value["ring"])
            assert len(figure.GetRingInfo().AtomRings()) == 1
            for key in value["ids"]:
                check_figure(figure, inputs[int(key)-1])
    if keys == ["0/R6+R7"]:
        for selected in (["0/R6"], ["0/R6", "0/R7"]):
            bins = objects(client.post(path+"manuscript/word", json=dict(
                digest=manuscript["digest"], variables=selected, sections=["actual"], editable=True)))
            for data, value in zip(bins, columns[0]["values"], strict=True):
                figure = read_joint_object(data, value["ring"])
                for key in value["ids"]:
                    check_figure(figure, inputs[int(key)-1])


def test_manual_reversal_preserves_per_row_map_and_reopens_without_duplicate(lab):
    client, root, _ = lab
    path = save_first(client, root, table(EITHER), SYMMETRIC)
    before = client.get(path + "/workspace/variables").json()
    row = before["rows"][0]
    assert row["swaps"] == [[6, 7]]
    assert not before["rows"][2].get("swaps")
    args = dict(group=row["groups"][0], line=row["line"], operation="swap", pair=[6, 7])
    plan = post(client, path + "/workspace/assignments/row-preview", json=args)
    assert client.get(path + "/workspace/variables").json() == before
    revision = root + "/revisions/" + apply(client, path, plan)
    updated = revision + "/workspace/"
    after = client.get(updated + "variables").json()
    column, = after["variables"]
    assert [v["ids"] for v in column["values"]] == [["001", "002"], ["003"]]
    assert all(r["rebuilt"] for r in after["rows"])
    assert after["rows"][0]["restores"] == [[6, 7]]
    cells = [r["cells"][column["key"]][0] for r in after["rows"]]
    assert cells[0]["id"] == cells[1]["id"]
    assert cells[1]["orientation"]["ring"] == before["variables"][0]["values"][0]["ring"]
    assert cells[0]["attachment_by_slot"]["R6"] == row["cells"][column["key"]][0]["attachment_by_slot"]["R7"]
    assert "attachment_by_slot" not in cells[2]
    assert client.get(updated + "variables").json()["rows"] == after["rows"]
    assert len(client.get(updated + "manuscript").json()["actual_columns"][0]["values"]) == 2
    reset = post(client, updated + "assignments/row-preview", json=args)
    previous = root + "/revisions/" + apply(client, revision, reset)
    restored = client.get(previous + "/workspace/variables").json()
    assert restored["variables"] == before["variables"]
    assert [r["cells"] for r in restored["rows"]] == [r["cells"] for r in before["rows"]]


def test_joint_projection_rejects_missing_or_disagreeing_source_records():
    _, _, trial = trial_for(ADJACENT, VALUES[:1])
    ring = trial_ring(trial, "001")
    value = dict(id=0, ring=ring, term=trial["auto"]["001"][0], lines=[2], ids=["001"])
    cell = dict(id=0, atoms=[5, 6, 7], attachments=[1, 2], alignment="unique")
    columns = [dict(key="0/"+s, slot=s, group="g", values=[deepcopy(value)]) for s in ring["slots"]]
    row = dict(line=2, cells={c["key"]: [deepcopy(cell)] for c in columns})
    snapshot = dict(variables=columns, rows=[row])
    assert len(display_review(snapshot)["variables"]) == 1
    row["cells"]["0/R7"][0]["attachments"] = [1, 3]
    with pytest.raises(ValueError, match="定位"):
        display_review(snapshot)
    columns[1]["values"][0]["ring"]["figure"] = "C1CCCC1"
    with pytest.raises(ValueError, match="来源或方向"):
        display_review(snapshot)
    columns.pop()
    with pytest.raises(ValueError, match="缺少一端"):
        display_review(snapshot)


def test_isotope_orients_the_ring_and_distinguishes_otherwise_interchangeable_ends():
    values = ["N[13CH]1C(N)CCO1", "N[13CH]1C(N)OCC1"]
    _, _, trial = trial_for("N[13CH]([*:6])C([*:7])N", values)
    assert not trial["pending"] and not trial["families"]
    for key, original in zip(("001", "002"), values):
        ring = trial_ring(trial, key)
        assert not ring["reversible"]
        check_figure(molecule(ring["figure"]), original, symmetric=True)


def test_two_adjacent_rings_with_the_same_drawing_keep_four_distinct_sources():
    core = "NC([*:6])C([*:7])C([*:8])C([*:9])C#N"
    group, (row,), trial = trial_for(core, ["NC1C(C2C(C#N)CCO2)CCO1"])
    terms = projection(group, row, trial["auto"]["001"])
    assert {tuple(v["slots"]) for v in trial["rings"].values()} == {("R6", "R7"), ("R8", "R9")}
    a, b = terms["R6", "R7"], terms["R8", "R9"]
    assert set(a["attachment_atoms"]) == {1, 2} and set(b["attachment_atoms"]) == {3, 4}
    assert not set(a["atom_indices"]) & set(b["atom_indices"])


def test_x_choice_outside_ring_is_retained():
    core = "Fc1[n:1]c(Cl)ccc1C([*:6])C([*:7])C#N"
    inputs = ["Fc1nc(Cl)ccc1C1C(C#N)CCO1", "Fc1cc(Cl)ccc1C1C(C#N)OCC1"]
    group = dict(core=normalize_markush_smiles(core), x_sites=1, atom_choices={"X1": ["CH", "N"]})
    rows = import_csv(table(inputs).encode(), retain_unspecified=True)
    trial = catalog(dict(formula=group, records=rows, history={}, protected=[]))
    for row, choice in zip(rows, ("X1=N", "X1=CH")):
        parts = trial["auto"][row["id"]]
        assert choice in parts and len(parts) == 2
        term, = (t for t in parts if t != choice)
        figure = molecule(trial["rings"][term]["figure"])
        assert len(figure.GetRingInfo().AtomRings()) == 1
        assert len(projection(group, row, parts)["R6", "R7"]["attachment_atoms"]) == 2


def test_batch_replay_counts_retained_centers_once_and_rejects_wrong_direction(monkeypatch):
    from scripts.diagnostics import workspace_batches as batch

    group, rows, trial = trial_for(ADJACENT, VALUES)
    stats = batch.replay(rows, group)
    assert stats["first_auto"] == stats["replay_auto"] == 5
    assert stats["incorrect"] == stats["incorrect_rows"] == stats["changed"] == 0
    assert stats["input_stereo_rows"] == 2

    # Substituting the other oxygen orientation cannot be repaired by
    # restoring tetrahedra, even if the rest of the candidate is unchanged.
    wrong = deepcopy(trial)
    wrong["auto"]["004"] = trial["auto"]["002"]
    monkeypatch.setattr(batch, "catalog", lambda payload: wrong)
    stats = batch.replay(rows, group)
    assert stats["incorrect"] == 2 and stats["incorrect_rows"] == 1
    assert stats["input_stereo_rows"] == 1
