"""Keep the pre-binding digest and the final, revision-bound proof compatible."""
from copy import deepcopy

from markush.project_access import scoped
from markush.stage1_assessments import Stage1Assessments
from markush.storage import encode, fingerprint
from markush.substituents.review import fragments, handlers
from markush.substituents.review.status import missing_fragment, pending_count, summarize
from tests.support.fragment_word import mixed
from tests.support.workspace_v2 import lab


def mixed_basis():
    records = [dict(line=n, id=str(n), problems=[]) for n in range(1, 8)]
    records[-1]["problems"] = ["invalid"]
    decisions = [{"line": 4, "kind": "lock"}]
    validation = dict(issues=[], rows=[dict(line=r["line"], id=r["id"], assignments=[]) for r in records])
    deferred = {
        "1": dict(line=1, disposition="undecided", choices=2),
        "2": dict(line=2, disposition="undecided", choices=1),
        "3": dict(line=3, disposition="unmatched", code="search_limited"),
        "4": dict(line=4, disposition="excluded"),
        "5": dict(line=5, disposition="undo"),
        "6": dict(line=6, disposition="unmatched"),
    }
    result = dict(validation=validation, verified_ids=[], deferred=deferred, source_revision="saved")
    return records, dict(groups=[], batch_id="batch"), result, decisions


def test_saved_review_digests_keep_field_order_and_status_precedence():
    # Frozen on d86ff9d. This deferred-only fixture has no library-dependent drawings or random IDs.
    first = handlers.review_data(*mixed_basis())
    final = handlers.bound_review(*mixed_basis())
    assert [r["status"] for r in first["rows"]] == [
        "ambiguous", "unconfirmed", "incomplete", "excluded", "excluded", "unassigned", "invalid",
    ]
    assert list(first) == ["rows", "variables", "counts", "diagrams", "stereo_preference", "digest"]
    assert first["digest"] == "4e3d23a33a3e4f2c3851f6bb07486e949a914f33a5a2b64545bb40221c5a974b"
    assert final["digest"] == "31f1852f07a33231abaff914c7d4b0c845b007d30c9931a8e6e5b09dc078c6f0"


def test_review_summary_preserves_inputs_and_counts_each_formula_once_per_row():
    rows = [
        dict(line=3, id="003", groups=["A", "B", "A"], reasons=[], status="verified", locked=True),
        dict(line=4, id="004", groups=["A"], reasons=[], status="skipped", stereo_only=True),
        dict(line=5, id="005", groups=["A"], reasons=["warning"], status="review"),
    ]
    columns = [dict(key="0/R1", values=[dict(lines=[5, 4, 3], pending=["stale"])])]
    saved = deepcopy((rows, columns))
    formulas = [("A", False), ("B", True)]
    first = summarize(rows, columns, formulas)
    assert first["variables"][0]["values"][0]["pending"] == ["005"]
    assert first["diagrams"] == [
        dict(name="A", assigned=3, confirmed=2, fixed=False),
        dict(name="B", assigned=1, confirmed=1, fixed=True),
    ]
    downgraded = [missing_fragment(row) for row in rows]
    assert "fragment_review_only" not in downgraded[-1]
    assert downgraded[-1]["reasons"][0] == "warning"
    assert pending_count(downgraded) == 3
    assert summarize(downgraded, columns, formulas)["variables"][0]["values"][0]["pending"] == ["005", "004", "003"]
    assert (rows, columns) == saved


def test_missing_verified_and_skipped_fragments_keep_pre_binding_digest(lab, monkeypatch):
    client, base = mixed(lab)
    project, _, revision = base.removeprefix("/api/projects/").split("/")
    with client.app.state.store.connection() as db:
        db.execute("BEGIN")
        row = scoped(db, "revisions", project, revision)
        basis = handlers.read_review_basis(db, project, revision, row, Stage1Assessments(), scoped)
    records, rules, checked, _ = basis
    # Simulate a single skipped stereo reminder on 011 in the isolated projection only.
    records[10]["warnings"] = ["unspecified_stereo"]
    checked["stereo_preference"]["skip"] = True
    first = handlers.review_data(*basis)
    assert first["counts"]["verified"] == 11 and first["counts"]["skipped"] == 1
    assert first["diagrams"][0]["confirmed"] == 12
    mapped = fragments._mapped_source
    missing = {"011", "012"}
    monkeypatch.setattr(fragments, "_mapped_source", lambda f, s, r: r["id"] not in missing and mapped(f, s, r))
    final = handlers.bound_review(*basis)
    expected_digest = fingerprint(encode([
        revision, rules["batch_id"], first["digest"], final["fragment_proof"],
    ]))
    assert final["digest"] == expected_digest
    assert final["counts"]["verified"] == final["diagrams"][0]["confirmed"] == 10
    assert final["counts"]["skipped"] == 0
    assert final["counts"]["review"] == pending_count(final["rows"]) == 2
    formerly_skipped, locked = final["rows"][-2:]
    assert formerly_skipped["id"] == "011" and locked["id"] == "012"
    assert formerly_skipped["fragment_review_only"] is False and "stereo_only" not in formerly_skipped
    assert locked["fragment_review_only"] is True and locked["locked"]
    for column in final["variables"]:
        for value in column["values"]:
            assert value["pending"] == [k for k in value["ids"] if k in missing]
