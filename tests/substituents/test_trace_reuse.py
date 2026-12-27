"""An incomplete historical chain must protect the choice without promoting it."""

from copy import deepcopy
import pytest

from markush.chemistry import import_csv, normalize_markush_smiles
from markush.agents.drawing_advisor import DrawingTools
from markush.contracts import DrawingComparison
from markush.revisions.mutations import combo_key
from markush.storage import decode, encode
from markush.substituents.drawing import catalog
from markush.substituents.drawing.identity import drawing_key, value_digest
from markush.substituents.drawing.ownership import history_protection
from tests.support import workspace_v2
from tests.support.stage1_drawing import pick, save, setup, start, good
from tests.support.workspace_review import apply
from tests.substituents.test_position_comparison import SINGLE, FIRST

lab = workspace_v2.lab


@pytest.mark.parametrize(
    "fault",
    [
        "wrong_revision",
        "old_scope",
        "other_scope",
        "other_claims",
        "other_batch",
        "intermediate_scope",
        "legacy_format",
        "old_owner",
        "old_selection",
        "manual",
        "batch",
        "missing_source",
        "repeat",
    ],
)
def test_every_source_must_prove_this_exact_choice(lab, fault):
    client, root, _ = lab
    _, _, _, path = setup((client, root))
    body, trial = start(client, root, path)
    first = save(client, path, dict(body, selections=[pick(trial, ["A", "B"])], excluded_ids=["C"]))
    body, _ = start(client, root, path, first)
    second = save(client, path, dict(body, undo_ids=["B"]))
    base = root + "/revisions/" + second
    (event,) = [e for e in good(client.get(base + "/workspace/variables"))["exceptions"] if e["id"] == "B"]
    restored = apply(
        client,
        base,
        workspace_v2.post(
            client, base + "/workspace/assignments/recover", json=dict(tokens=[event["token"]])
        ),
    )
    with client.app.state.store.connection(write=True) as db:

        def read(rev):
            return decode(
                db.execute(
                    "SELECT decisions FROM stage1_drawing_history WHERE revision_id=?", (rev,)
                ).fetchone()[0]
            )

        rules = decode(db.execute("SELECT data FROM revisions WHERE id=?", (restored,)).fetchone()[0])
        assert "B" in history_protection(rules["groups"][0], catalog.history_for(db, restored))[1]
        target = restored if fault in ("wrong_revision", "repeat", "missing_source") else first
        history = read(target)
        item = history["B"]
        if fault == "wrong_revision":
            item["source"] = second
        if fault in ("old_scope", "repeat"):
            item["context"] = "out-of-date"
        if fault in ("other_scope", "other_claims", "other_batch", "intermediate_scope", "legacy_format"):
            revision = second if fault == "intermediate_scope" else first
            raw = db.execute("SELECT data FROM revisions WHERE id=?", (revision,)).fetchone()[0]
            origin = decode(raw)
            if fault in ("other_scope", "intermediate_scope"):
                origin["scope"] = "open" if origin["scope"] != "open" else "finite"
            if fault == "other_batch":
                origin["batch_id"] += "-different"
            if fault == "other_claims":
                origin["claims"] = [] if origin["claims"] else [{"name": "other"}]
            basis = [origin["batch_id"], origin["scope"], origin["claims"]]
            if fault == "legacy_format":
                origin["write_combination_limits"] = not origin.get("write_combination_limits")
                basis.append(origin["write_combination_limits"])
            db.execute("UPDATE revisions SET data=? WHERE id=?", (encode(origin), revision))
            if revision == first:
                item["context"] = value_digest(basis)
        if fault == "old_owner":
            item["state"]["name"] = "not the owner"
        if fault == "old_selection":
            item["state"]["parts"] = ["Cl[*:88]"]
        if fault == "manual":
            item["manual_confirmation"] = dict(revision=first)
        if fault == "batch":
            item["batch_source"] = "previous"
        if fault == "missing_source":
            item.pop("source")
        db.execute(
            "UPDATE stage1_drawing_history SET decisions=? WHERE revision_id=?", (encode(history), target)
        )
        if fault in ("repeat", "missing_source"):
            # Simulate the same drawing being confirmed again. No new permission to teach.
            copy_of_parent = dict(id=restored, data=encode(rules))
            current = read(restored)["B"]
            updates = {"B": {k: deepcopy(current[k]) for k in ("drawing", "chosen", "before")}}
            db.execute("DELETE FROM stage1_drawing_history WHERE revision_id=?", (second,))
            catalog.inherit_teaching(db, second, rules, updates, parent=copy_of_parent)
            fresh = read(second)
            assert (
                fresh["B"].get("origin_unverified")
                and "B" in history_protection(rules["groups"][0], fresh)[0]
            )
        records = catalog.history_for(db, restored)
        protected, taught = history_protection(rules["groups"][0], records)
        if fault == "legacy_format":
            assert "B" in protected and "B" in taught
        else:
            assert "B" in protected and "B" not in taught and records["B"].get("origin_unverified")
        assert read(target) == history


def test_comparison_rejects_historical_examples_when_current_pins_change_the_question():
    core = "N#Cc1nnc({})c2ccccc12"
    csv = "id,SMILES\n" + "".join(f"{i},{core.format(t)}\n" for i, t in enumerate(SINGLE, 1))
    rows = import_csv(csv.encode())
    formula = dict(core=normalize_markush_smiles(core.format("[*:8][*:14]")))
    trial = catalog.catalog(dict(records=rows, formula=formula, protected=[], history={}))
    choice = next(p for p in trial["position_choices"] if p["id"] == FIRST)["options_by_id"]["1"]
    fam = next(f for f in trial["families"] if "1" in f["ids"])
    selected = next(o for o in fam["options"] if o["key"] == choice)
    selected["suggested_ids"] = ["1"]
    parts = selected["assignments"]["1"]
    body = DrawingComparison(
        job_id="test",
        expected_head=None,
        selections=[dict(family=fam["key"], option=choice, ids=["1"])],
        held_ids=["1"],
        family=None,
        use_model=False,
    )
    trial["undoable_ids"] = ["1"]
    saved = dict(
        drawing=drawing_key(formula),
        chosen=list(combo_key(parts)),
        state=dict(name="G", formula=formula, parts=parts),
    )
    for pins, n in (([], 1), ([dict(atom=1)], 0)):
        trial["pins"] = pins
        tools = DrawingTools("test", None, rows, None, {"1": saved}, [], trial, body)
        assert tools.members and all(item["taught_checked"] == n for item in tools.inspect(tools.members))
        if pins:
            assert not tools.transfer()
            assert tools._unconfirmed == {"1"}
