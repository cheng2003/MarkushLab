"""A saved choice may vote on another row only after checking every port and its origin."""

from copy import deepcopy

import pytest

from markush.contracts import DrawingLesson
from markush.revisions.conflicts import Stage1Conflict
from markush.revisions.mutations import combo_key
from markush.substituents.drawing import ownership
from markush.substituents.drawing.identity import drawing_key
from markush.substituents.drawing.lesson import lesson_inputs


def example(four):
    core = "c1c([*:3])nc([*:8])c([*:21])c1" + ("[*:31]" if four else "")
    parts = ["F[*:3]", "C[C@H](O)[*:8]", "NCC[*:21]"]
    if four:
        parts.append("[13CH3][*:31]")
    formula = {"core": core}
    saved = dict(
        drawing=drawing_key(formula),
        chosen=list(combo_key(parts)),
        state=dict(name="原组", formula=formula, parts=parts),
    )
    pick = dict(family="F1", option="O1", ids=["old"])
    option = dict(key="O1", assignments={"old": list(reversed(parts))}, suggested_ids=["old"])
    trial = dict(
        **formula,
        families=[dict(key="F1", ids=["old"], options=[option])],
        undoable_ids=["old"],
        excluded_ids=[],
        protected_ids=[],
    )
    return trial, [pick], {"old": saved}


@pytest.mark.parametrize("four", [False, True])
def test_only_exact_saved_rule_votes_even_if_the_option_number_is_unchanged(four):
    trial, initial, history = example(four)
    proof = deepcopy((trial, initial, history))
    assert ownership.confirmed_lessons(trial, initial, history) == {"old": "O1"}
    assert not ownership.confirmed_lessons(trial, initial, history, deadline=0)
    assert (trial, initial, history) == proof
    old = history["old"]
    group = dict(core=trial["core"], assignments={"old": old["state"]["parts"]})
    for field in ("manual_confirmation", "batch_source", "review_only", "origin_unverified", "excluded"):
        marked = {"old": {**old, field: True}}
        assert ownership.history_protection(group, marked) == ({"old"}, set())
        assert not ownership.confirmed_lessons(trial, initial, marked)
    assert not ownership.confirmed_lessons(trial, initial + initial, history)
    assert not ownership.confirmed_lessons(trial, [dict(initial[0], family="F2")], history)
    for replacement in (
        dict(excluded_ids=["old"]),
        dict(protected_ids=["old"]),
        dict(undoable_ids=[]),
        dict(core=trial["core"].replace("[*:8]", "[*:18]")),
        dict(pins={"R3": "L"}),
    ):
        assert not ownership.confirmed_lessons({**trial, **replacement}, initial, history)
    for mutation in (
        ["F[*:21]", "C[C@H](O)[*:8]", "NCC[*:3]"],
        ["F[*:3]", "C[C@@H](O)[*:8]", "NCC[*:21]"],
        ["F[*:3]", "CC(O)[*:8]", "NCC[*:21]"],
        ["F[*:3]", "C[C@H](O)[*:8]"],
    ):
        changed = deepcopy(trial)
        changed["families"][0]["options"][0]["assignments"]["old"] = mutation + old["state"]["parts"][3:]
        assert not ownership.confirmed_lessons(changed, initial, history)
    if four:
        changed = deepcopy(trial)
        changed["families"][0]["options"][0]["assignments"]["old"][0] = "C[*:31]"
        assert not ownership.confirmed_lessons(changed, initial, history)
    for change in (dict(conflict=True), dict(parts=["F[*:3]"]), dict(formula={"core": "C[*:3]"})):
        inconsistent = {"old": dict(old, state={**old["state"], **change})}
        assert ownership.history_protection(group, inconsistent) == ({"old"}, set())
        assert not ownership.confirmed_lessons(trial, initial, inconsistent)


def test_ambiguous_replay_is_not_a_vote_even_when_one_copy_matches():
    trial, initial, history = example(True)
    options = trial["families"][0]["options"]
    options.append(dict(options[0], key="O2"))
    assert not ownership.confirmed_lessons(trial, initial, history)


def test_legacy_explicit_reuse_fails_closed_but_a_new_authorized_choice_still_works():
    trial, initial, history = example(True)
    trial["auto"] = {}
    args = dict(job_id="saved", expected_head="version", selections=initial, example_ids=["old"])
    assert lesson_inputs(trial, DrawingLesson(**args), history) == (set(), {"old": "O1"})
    with pytest.raises(Stage1Conflict):
        lesson_inputs(trial, DrawingLesson(**args, manual_ids=[]), history)
    history["old"]["origin_unverified"] = True
    with pytest.raises(Stage1Conflict):
        lesson_inputs(trial, DrawingLesson(**args), history)
    assert lesson_inputs(trial, DrawingLesson(**args, manual_ids=["old"]), history) == (set(), {"old": "O1"})
    assert history["old"]["origin_unverified"]
