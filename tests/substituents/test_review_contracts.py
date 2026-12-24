"""Old imports, current endpoints and the saved review must describe one assignment."""
from importlib import import_module

from fastapi import HTTPException
import pytest

from markush.app import create_app
from markush.substituents.review import handlers
from tests.support.fragment_word import mixed
from tests.support.workspace_v2 import lab


@pytest.mark.parametrize("legacy, current", [
    ("workspace_review", "handlers"),
    ("workspace_proof", "proof"),
    ("workspace_stereo", "stereo"),
    ("workspace_fragments", "fragments"),
    ("joint_values", "joint_values"),
])
def test_legacy_import_shares_live_implementation(legacy, current):
    old = import_module("markush." + legacy)
    assert old is import_module("markush.substituents.review." + current)


def test_variable_export_keeps_the_existing_schema_component(tmp_path):
    schema = create_app(tmp_path, run_worker=False).openapi()
    route = "/api/projects/{project}/revisions/{revision}/workspace/variables/word"
    request = schema["paths"][route]["post"]["requestBody"]["content"]["application/json"]
    key = "markush__workspace_review__Selection"
    assert request["schema"]["$ref"] == "#/components/schemas/" + key
    assert key in schema["components"]["schemas"]


def test_inconsistent_trace_still_reports_conflict_at_review_entry():
    with pytest.raises(HTTPException) as error:
        handlers.review_data([{"line": 2}], {"groups": []}, {"validation": {"rows": []}}, [])
    assert error.value.status_code == 409
    assert error.value.detail == "核验明细不完整，请重新核算。"


def test_missing_source_stays_locked_and_pending_in_both_views(lab, monkeypatch):
    client, base = mixed(lab)
    legacy = import_module("markush.workspace_fragments")
    mapped = legacy._mapped_source

    def compare_views(pending):
        matrix = client.get(base + "/workspace/variables").json()
        desk = client.get(base + "/workspace/manuscript").json()
        for key in ("counts", "diagrams", "fragment_sets", "fragment_pending", "fragment_proof"):
            assert matrix[key] == desk[key]
        assert desk["check"]["pending"] == pending
        assert matrix["counts"]["verified"] == matrix["diagrams"][0]["confirmed"] == 12 - pending
        for column, source in zip(matrix["variables"], desk["variables"], strict=True):
            assert column["key"] == source["key"]
            assert column["source_digest"] == source["source_digest"]
            for value, entry in zip(column["values"], source["values"], strict=True):
                assert value["pending"] == entry["pending"]
        for first, second in zip(matrix["rows"], desk["rows"], strict=True):
            assert first == {key: value for key, value in second.items() if key != "wording"}
        exception, = (row for row in matrix["rows"] if row["id"] == "012")
        assert exception["locked"]
        return exception

    assert compare_views(0)["status"] == "verified"
    monkeypatch.setattr(legacy, "_mapped_source", lambda f, s, r: r["id"] != "012" and mapped(f, s, r))
    exception = compare_views(1)
    assert exception["status"] == "review" and exception["fragment_review_only"]
