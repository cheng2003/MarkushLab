"""The two saved directions belong to the row, even for identical input molecules."""

from io import BytesIO
from zipfile import ZipFile

import pytest
from docx import Document

from markush.chemistry import normalize_markush_smiles
from markush.formulas.designs.proposals import evaluate
from markush.revisions.mutations import combo_key
from markush.substituents.drawing.catalog import catalog_version
from markush.substituents.drawing.identity import drawing_key
from markush.substituents.matching import adjacent_rings, site_equivalence
from tests.support import stage_01
from tests.support.drawing_rematch import retry
from tests.support.feedback_followup import read_joint_object
from tests.support.single_formula_review import samples
from tests.support.stage1_drawing import good, setup, start, wait_job
from tests.support.workspace_review import apply

project_client = stage_01.project_client
CORE = "NC([*:6])C([*:7])N"
FORMULA = dict(core=normalize_markush_smiles(CORE))
INPUT = "NC1C(N)CCO1"
OXYGEN_AT_6 = ["C(C[*:7])O[*:6]"]
OXYGEN_AT_7 = ["C(C[*:6])O[*:7]"]


@pytest.mark.parametrize("order", ["AB", "BA"])
@pytest.mark.parametrize(
    "raw,atoms,bonds,anchors",
    [
        (INPUT, [4, 5, 6], [3, 4, 5, 6], (1, 2)),
        ("O1CCC(N)C1N", [0, 1, 2], [0, 1, 2, 6], (5, 3)),
    ],
)
def test_redraw_keeps_each_ordered_endpoint_through_reopen_and_word(
    project_client, order, raw, atoms, bonds, anchors
):
    data = "ID,SMILES\n" + "".join(f"{key},{raw}\n" for key in order)
    c, root, batch, path = setup(project_client, data.encode())
    expected = {"A": OXYGEN_AT_6, "B": OXYGEN_AT_7}
    group = dict(name="G", core=CORE, assignments=expected)
    head, _ = stage_01.save_rules(c, root, batch, [group])
    body, trial = start(c, root, path, head, CORE)
    assert trial["auto"] == expected
    assert not trial["families"] and not trial["pending"] and not trial["undoable_ids"]
    plan = good(c.post(path + "/preview", json=body))
    assert not plan["strict"]["drawing_summary"].get("ownership_changes")
    assert plan["strict"]["requires_confirmation"]
    token = dict(preview_id=plan["preview_id"], expected_head=head)
    assert c.post(path + "/apply", json=dict(token, confirmed=False)).status_code == 409
    assert good(c.get(root))["project"]["head_id"] == head
    saved = good(c.post(path + "/apply", json=dict(token, confirmed=True)))
    assert set(wait_job(c, root, saved["job_id"])["verified_ids"]) == set(order)
    revision = root + "/revisions/" + saved["revision_id"]
    (stored,) = good(c.get(revision))["revision"]["data"]["groups"]
    assert stored["assignments"] == expected
    url = revision + "/workspace/variables"
    packet = good(c.get(url))
    (column,) = packet["variables"]
    (value,) = column["values"]
    assert column["key"] == "0/R6+R7" and set(value["ids"]) == set(order)
    endpoints = {"A": anchors, "B": anchors[::-1]}
    assert [row["id"] for row in packet["rows"]] == list(order)
    for row in packet["rows"]:
        (cell,) = row["cells"][column["key"]]
        assert row["rebuilt"] and cell["alignment"] == "unique"
        assert cell["atoms"] == atoms and cell["bond_indices"] == bonds
        a, b = endpoints[row["id"]]
        assert cell["attachment_by_slot"] == {"R6": a, "R7": b}
    assert good(c.get(url))["rows"] == packet["rows"]

    # Read the editable ring, identify the side touching oxygen and check the
    # other row's actual (one-based) anchors in the exported reversal note.
    for actual in (False, True):
        options = dict(digest=packet["digest"], variables=[column["key"]], actual=actual, editable=True)
        word = c.post(url + "/word", json=options)
        assert word.status_code == 200
        with ZipFile(BytesIO(word.content)) as doc:
            (binary,) = [doc.read(name) for name in doc.namelist() if name.endswith(".bin")]
        figure = read_joint_object(binary, value["ring"])
        (oxygen_side,) = [
            end.GetAtomMapNum()
            for end in figure.GetAtoms()
            if not end.GetAtomicNum()
            and any(n.GetSymbol() == "O" for n in end.GetNeighbors()[0].GetNeighbors())
        ]
        representative = "A" if oxygen_side == 1 else "B"
        assert value["term"] == expected[representative][0]
        other = "B" if representative == "A" else "A"
        a, b = endpoints[other]
        notes = [p.text for p in Document(BytesIO(word.content)).paragraphs if "相对代表图反向" in p.text]
        assert notes == [
            f"第 1 项 · 编号 {other} 相对代表图反向，实际连接 R6 → 原子 {a + 1}、R7 → 原子 {b + 1}。"
        ]


def test_manual_exchange_still_overrides_the_saved_direction(project_client):
    c, root, batch, path = setup(project_client, f"ID,SMILES\nA,{INPUT}\nB,{INPUT}\n".encode())
    group = dict(name="G", core=CORE, assignments={"A": OXYGEN_AT_6, "B": OXYGEN_AT_7})
    head, _ = stage_01.save_rules(c, root, batch, [group])
    base = root + "/revisions/" + head
    choice = dict(group="G", line=2, operation="swap", pair=[6, 7])
    preview = good(c.post(base + "/workspace/assignments/row-preview", json=choice))
    (change,) = preview["strict"]["drawing_summary"]["ownership_changes"]
    assert change["id"] == "A"
    assert change["before"][0]["attachment_by_slot"] == {"R6": 1, "R7": 2}
    assert change["after"][0]["attachment_by_slot"] == {"R6": 2, "R7": 1}
    updated = apply(c, base, preview)
    from markush.substituents.drawing.catalog import history_for, history_protection

    with c.app.state.store.connection() as db:
        history = history_for(db, updated)
    assert history["A"]["manual_confirmation"]["revision"] == updated
    saved = good(c.get(root + "/revisions/" + updated))["revision"]["data"]["groups"][0]
    assert history_protection(saved, history) == ({"A"}, set())
    _, trial = start(c, root, path, updated, CORE)
    assert trial["auto"] == {"B": OXYGEN_AT_7} and trial["undoable_ids"] == ["A"]
    (suggested,) = [o for f in trial["families"] for o in f["options"] if o["suggested_ids"]]
    assert suggested["assignments"]["A"] == OXYGEN_AT_7


def test_representative_and_drawing_respect_lock_lesson_and_rewritten_terms():
    rows = samples(INPUT, INPUT, INPUT, INPUT)
    assignments = {r["id"]: ["[*:6]OCC[*:7]"] for r in rows}
    group = dict(core=CORE, assignments=assignments)
    lesson = dict(drawing=drawing_key(FORMULA), chosen=list(combo_key(OXYGEN_AT_7)))
    history = {"a1": lesson}
    result = retry(FORMULA, rows[::-1], [group], history=history, locked=["a0"])
    assert result["protected_ids"] == ["a0"] and result["undoable_ids"] == ["a1"]
    assert result["auto"] == {"a2": OXYGEN_AT_6, "a3": OXYGEN_AT_6}
    (choice,) = [o for f in result["families"] for o in f["options"] if "a1" in o["suggested_ids"]]
    assert choice["assignments"]["a1"] == OXYGEN_AT_7
    constraints = dict(previous=dict(groups=[group]), protected=["a0"], history=history)
    _, auto, pending = evaluate(FORMULA, rows, constraints=constraints)
    assert auto == result["auto"] and set(pending) == {"a0", "a1"}


def test_missing_or_changed_evidence_cannot_authorize_reversal(monkeypatch):
    rows = samples(INPUT, INPUT, INPUT, INPUT, INPUT)
    group = dict(core=CORE, assignments={r["id"]: OXYGEN_AT_6 for r in rows})
    group["assignments"]["a1"] = ["C(C[*:7])S[*:6]"]
    group["partial_evidence"] = {"a2": ["missing"]}
    duplicate = dict(core=CORE, assignments={"a3": OXYGEN_AT_7})
    original = site_equivalence._projection

    def without_ends(row, *args):
        terms = original(row, *args)
        if row["id"] == "a0":
            for term in terms or ():
                term.pop("attachment_by_slot", None)
        return terms

    monkeypatch.setattr(site_equivalence, "_projection", without_ends)
    trial = retry(FORMULA, rows, [group, duplicate])
    assert trial["auto"] == {"a4": OXYGEN_AT_6}
    assert trial["protected_ids"] == ["a2", "a3"]
    assert {key for f in trial["families"] for key in f["ids"]} == {"a0", "a1"}


def test_changed_formula_or_constraints_never_inherit_symmetric_endpoints():
    rows = samples(INPUT)
    group = dict(core=CORE, assignments={"a0": OXYGEN_AT_6})
    for changed in ("NC([*:6])=C([*:7])N", "N[13CH]([*:6])C([*:7])N", "NC([*:8])C([*:9])N"):
        assert retry(FORMULA, rows, [dict(group, core=changed)])["auto"] == {"a0": OXYGEN_AT_7}
    for restriction in (dict(combinations=[]), dict(sub_definitions=[dict(site=6)])):
        assert retry(FORMULA, rows, [dict(group, **restriction)])["protected_ids"] == ["a0"]
    assert not retry(FORMULA, rows, [group], pins=[dict(core=FORMULA["core"], atoms=[1])])["auto"]


@pytest.mark.parametrize(
    "prior", [[], ["[*:6]OCC"], ["C(C[*:7])C=[*:6]"], ["C(C[*:7])C[*:6]"], ["C(C[*:7])O[*:9]"]]
)
def test_incomplete_or_wrong_old_ring_cannot_fall_back_to_a_fresh_direction(prior):
    group = dict(core=CORE, assignments={"a0": prior})
    trial = retry(FORMULA, samples(INPUT), [group])
    assert not trial["auto"] and len(trial["families"][0]["options"]) == 2


def test_old_pin_and_stale_input_are_never_silently_replaced():
    group = dict(core=CORE, assignments={"a0": OXYGEN_AT_6})
    rows = samples(INPUT)
    assert not retry(FORMULA, rows, [dict(group, pins=[dict(core=CORE, atoms=[1])])])["auto"]
    for raw in (None, "NC1C(N)CCO1.Cl", "N[C@@H]1[C@H](N)CCO1"):
        assert not retry(FORMULA, [dict(rows[0], raw=raw)], [group])["auto"]


def test_chiral_ring_keeps_exact_isomer_only():
    rows = samples("NC1C(N)[C@@H](O)CO1", "NC1C(N)[C@H](O)CO1")
    marked = ["O[C@@H](CO[*:7])[*:6]"]
    group = dict(core=CORE, assignments={"a0": marked, "a1": marked})
    trial = retry(FORMULA, rows, [group])
    assert trial["auto"] == {"a0": marked}
    assert trial["families"][0]["ids"] == ["a1"]


def test_identical_ends_and_independent_branches_gain_no_ordered_direction():
    rows = samples("NC1C(N)CCC1", "NC(F)C(Cl)N", INPUT)
    assignments = {"a0": ["C(C[*:6])C[*:7]"], "a1": ["F[*:6]", "Cl[*:7]"], "a2": OXYGEN_AT_6}
    trial = retry(FORMULA, rows, [dict(core=CORE, assignments=assignments)])
    assert trial["auto"] == {"a0": assignments["a0"], "a2": OXYGEN_AT_6}
    (ring,) = site_equivalence.preview_terms(rows[0], FORMULA, trial["auto"]["a0"])
    assert "attachment_by_slot" not in ring
    (family,) = trial["families"]
    assert family["ids"] == ["a1"] and len(family["options"]) == 2


def test_only_reversible_graphs_expire_previous_drawing_jobs(project_client, monkeypatch):
    c, root, batch, path = setup(project_client, f"ID,SMILES\nA,{INPUT}\n".encode())
    group = dict(name="G", core=CORE, assignments={"A": OXYGEN_AT_6})
    head, _ = stage_01.save_rules(c, root, batch, [group])
    unrelated = dict(core="NC([*:6])C([*:7])C#N")
    with monkeypatch.context() as old:
        old.setattr(adjacent_rings, "has_reversible_ports", lambda *_: False)
        unchanged = catalog_version(unrelated)
        stale, original = start(c, root, path, head, CORE)
        assert original["auto"] == {"A": OXYGEN_AT_7}
    assert catalog_version(unrelated) == unchanged
    assert c.post(path + "/preview", json=stale).status_code == 409
    fresh, trial = start(c, root, path, head, CORE)
    assert fresh["job_id"] != stale["job_id"] and trial["auto"] == {"A": OXYGEN_AT_6}
