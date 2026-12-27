"""A long shared history must check each row without rereading every version per row."""

import sqlite3

import pytest

from markush.infrastructure.serialization import encode
from markush.revisions.mutations import combo_key
from markush.substituents.drawing.catalog import history_for
from markush.substituents.drawing.identity import drawing_key, value_digest
from markush.substituents.drawing.ownership import history_protection


@pytest.mark.parametrize("versions, size", [(40, 101), (65, 16)])
def test_shared_history_checks_each_row_without_repeating_the_chain(versions, size):
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE revisions(id PRIMARY KEY,project_id,batch_id,parent_id,stage,data);
        CREATE TABLE audit(target,project_id,action);
        CREATE TABLE jobs(target,project_id,kind,payload);
        CREATE TABLE stage1_drawing_history(revision_id PRIMARY KEY,decisions);
        INSERT INTO audit VALUES('0','P','revision.batch_drawing');
    """)
    formula = dict(core="CCc1ccc([*:1])cc1")
    parts = {str(i): [["Cl[*:1]"], ["F[*:1]"], ["Br[*:1]"]][i % 3] for i in range(size)}
    group = dict(**formula, name="G", assignments=parts)
    data = dict(batch_id="B", scope="finite", claims=[], groups=[group])
    choices = {
        key: dict(
            source="0",
            context=value_digest(["B", "finite", []]),
            chosen=list(combo_key(value)),
            drawing=drawing_key(group),
            state=dict(name="G", formula=formula, parts=value),
        )
        for key, value in parts.items()
    }
    for j in range(versions):
        db.execute(
            "INSERT INTO revisions VALUES (?,'P','B',?,1,?)",
            (str(j), str(j - 1) if j else None, encode(data)),
        )
        db.execute("INSERT INTO jobs VALUES (?,'P','coverage','{}')", (str(j),))
        saved = choices.copy()
        if j == versions // 2:
            saved["2"] = dict(saved["2"], manual_confirmation={"revision": str(j)})
            saved["3"] = dict(saved["3"], state={"name": "wrong group"})
            del saved["4"]
            saved["5"] = dict(saved["5"], state={"name": "G", "formula": None})
            saved["6"] = dict(saved["6"], source="unrelated")
        db.execute("INSERT INTO stage1_drawing_history VALUES (?,?)", (str(j), encode(saved)))
    reads = []
    db.set_trace_callback(lambda q: reads.append(1) if "SELECT r.parent_id" in q else None)
    history = history_for(db, str(versions - 1))
    db.close()
    rejected = {"2", "3", "4", "5", "6"}
    assert history_protection(group, history) == (set(parts), set(parts) - rejected)
    assert {k for k, v in history.items() if v.get("origin_unverified")} == rejected
    # The terminal and current snapshot may be reloaded after eviction.
    assert len(reads) <= versions + 3
