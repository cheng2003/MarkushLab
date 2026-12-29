from copy import deepcopy

from scripts.check_contracts import check


def test_only_project_permission_contract_is_added(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKUSH_LOCAL_ONLY", "1")
    from markush.app import create_app

    current = {"api": create_app(data_dir=tmp_path / "data", run_worker=False).openapi()}
    prior = deepcopy(current)
    endpoint = "/api/projects/{project}/preview-permission"
    name = "ProjectPreviewPermission"
    del prior["api"]["paths"][endpoint]
    del prior["api"]["components"]["schemas"][name]
    assert check(prior, current) == []
    for field, change in (
        ("allow_anonymous", {"default": True}),
        ("expected_version", {"minimum": False}),
        ("expected_version", {"type": "string"}),
    ):
        updated = deepcopy(current)
        updated["api"]["components"]["schemas"][name]["properties"][field].update(change)
        assert check(prior, updated) == ["API contract changed"]
    updated = deepcopy(current)
    del updated["api"]["paths"][endpoint]["put"]["requestBody"]
    assert check(prior, updated) == ["API contract changed"]
