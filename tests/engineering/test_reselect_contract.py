"""Permit only the opt-in flag on FragmentPick, with no other schema drift."""

from copy import deepcopy

from scripts.check_contracts import check


def test_replace_previous_is_bound_to_optional_false_fragment_pick_flag():
    model = {
        "properties": {"cut": {"type": "string"}},
        "required": ["cut"],
    }
    before = {"components": {"schemas": {"FragmentPick": model}}, "paths": {"/preview": {}}}
    after = deepcopy(before)
    after["components"]["schemas"]["FragmentPick"]["properties"]["replace_previous"] = {
        "default": False, "title": "Replace Previous", "type": "boolean",
    }
    assert not check({"api": before}, {"api": after})
    for change in ("default", "required", "type", "other", "route"):
        api = deepcopy(after)
        pick = api["components"]["schemas"]["FragmentPick"]
        if change == "required":
            pick["required"].append("replace_previous")
        elif change == "other":
            pick["properties"]["cut"]["type"] = "integer"
        elif change == "route":
            del api["paths"]["/preview"]
        else:
            pick["properties"]["replace_previous"][change] = True if change == "default" else "string"
        assert check({"api": before}, {"api": api}) == ["API contract changed"]
    assert check({"api": after}, {"api": before}) == ["API contract changed"]
