"""Check the exact increment over an otherwise unchanged isolated API."""

from copy import deepcopy

from scripts.check_contracts import check


def test_preview_api_delta_is_narrow(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKUSH_LOCAL_ONLY", "1")
    from markush.app import create_app

    app = create_app(data_dir=tmp_path / "data", static_dir=tmp_path / "static", run_worker=False)
    actual = {"api": app.openapi()}
    before = deepcopy(actual)
    root = "/api/projects/{project}/batches/{batch}/drawing/"
    del before["api"]["paths"][root + "agent"]
    schemas = before["api"]["components"]["schemas"]
    del schemas["ProjectPreference"], schemas["PreviewAdvice"]
    props = schemas["DrawingLesson"]["properties"]
    del props["project_rule"], props["coach"]
    assert check(before, actual) == []
    for name, field, change in (
        ("DrawingLesson", "coach", {"default": True}),
        ("PreviewAdvice", "consent", {"default": True}),
        ("PreviewAdvice", "consent", {"default": 0}),
        ("ProjectPreference", "groups", {"minItems": True}),
        ("PreviewAdvice", "use_model", {"type": "integer"}),
        ("ProjectPreference", "sites", {"maxItems": 8}),
        ("ProjectPreference", "basis", {"pattern": ".*"}),
        ("DrawingAssist", "job_id", {"maxLength": 100}),
    ):
        changed = deepcopy(actual)
        changed["api"]["components"]["schemas"][name]["properties"][field].update(change)
        assert check(before, changed) == ["API contract changed"]
    for suffix in ("agent", "learn"):
        changed = deepcopy(actual)
        changed["api"]["paths"][root + suffix]["post"]["parameters"] = []
        assert check(before, changed) == ["API contract changed"]
