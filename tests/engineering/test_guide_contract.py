"""Allow exactly one additive route and the explicit, optional round-trip flag."""

from copy import deepcopy

from scripts.check_contracts import check

ROOT = "/api/projects/{project}/batches/{batch}/drawing/"
LEARN = {
    "post": {
        "summary": "Learn Drawing",
        "operationId": "learn_drawing_api_projects__project__batches__batch__drawing_learn_post",
        "responses": {"200": {}},
    }
}


def test_additive_guide_is_bound_to_the_same_lesson_contract():
    body = {"properties": {"consent": {"type": "boolean", "default": False}}, "required": ["job_id"]}
    before = {"paths": {ROOT + "learn": LEARN}, "components": {"schemas": {"DrawingLesson": body}}}
    after = deepcopy(before)
    guide = after["paths"][ROOT + "guide"] = deepcopy(LEARN)
    guide["post"].update(
        summary="Guide Drawing",
        operationId="guide_drawing_api_projects__project__batches__batch__drawing_guide_post",
    )
    after["components"]["schemas"]["DrawingLesson"]["properties"]["refine"] = {
        "type": "boolean",
        "default": False,
        "title": "Refine",
    }
    assert not check({"api": before}, {"api": after})
    for change in ("default", "required", "grant", "response", "extra", "drop"):
        api = deepcopy(after)
        lesson = api["components"]["schemas"]["DrawingLesson"]
        if change == "default":
            lesson["properties"]["refine"]["default"] = True
        elif change == "required":
            lesson["required"].append("refine")
        elif change == "grant":
            lesson["properties"]["consent"]["default"] = True
        elif change == "response":
            api["paths"][ROOT + "guide"]["post"]["responses"] = {}
        elif change == "drop":
            del api["paths"][ROOT + "learn"]
        else:
            api["paths"][ROOT + "apply"] = LEARN
        assert check({"api": before}, {"api": api}) == ["API contract changed"]
    assert check({"api": after}, {"api": before}) == ["API contract changed"]
