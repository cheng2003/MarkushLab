"""Representative questions use untouched menus and only estimate local rule coverage."""

from copy import deepcopy

import pytest

from markush.chemistry import import_csv, normalize_markush_smiles
from markush.contracts import DrawingLesson
from markush.revisions.changes import Stage1Conflict
from markush.substituents.drawing import guide as engine
from markush.substituents.drawing.catalog import catalog
from markush.substituents.drawing.scratch import job_payload
from tests.support.review_examples import OTHERS, PAIR, series, table


def menu(values, protected=(), core=PAIR):
    rows = import_csv(table(values).encode(), retain_unspecified=True)
    group = dict(core=normalize_markush_smiles(core), x_sites=None, atom_choices=None)
    return catalog(job_payload(group, None, False, "", rows, dict(history={}, protected=list(protected))))


def mixed(*tails):
    return menu([f"Fc1cc({t})ccc1{b}" for t, b in zip(tails, OTHERS)])


def query(trial, **kwargs):
    body = DrawingLesson(job_id="demo", expected_head=None, **kwargs)
    return engine.guide(None, None, [], None, {}, [], trial, body)


def selected(trial, key, index=0):
    family = next(f for f in trial["families"] if key in f["ids"])
    return dict(family=family["key"], option=family["options"][index]["key"], ids=[key])


def test_show_one_real_question_but_never_choose_or_send(monkeypatch):
    from markush.substituents.drawing import lesson

    monkeypatch.setattr(lesson, "request_advice", lambda *a, **k: pytest.fail("unexpected model call"))
    monkeypatch.setattr(lesson, "trial_plan", lambda *a, **k: pytest.fail("unexpected preview"))
    trial = menu(series("12")[1])
    original = deepcopy(trial)
    result = query(trial)
    assert trial == original
    assert result["checked"] == result["remaining"] == 12
    assert not result["partial"] and "picks" not in result and "ids" not in result
    q = result["question"]
    assert q["id"] == "001" and q["family"] == selected(trial, "001")["family"]
    assert q["low"] == q["high"] == 11 and q["reason"]
    assert q["affected"] == [f"{i:03d}" for i in range(2, 13)]
    assert q["choices"] == [
        dict(option=selected(trial, "001", i)["option"], count=11, ids=q["affected"]) for i in range(2)
    ]
    trial["families"].reverse()
    for family in trial["families"]:
        family["options"].reverse()
        family["ids"].reverse()
    assert query(trial) == result


def test_rank_by_consequences_across_families_including_the_weaker_answer():
    # First row has one unique C-N boundary. Its C-C cut reaches four,
    # but the other answer never transfers. Each CCO can instead reach 3..4.
    trial = mixed("CCN", "CCO", "CCO", "CCO", "CCO")
    q = query(trial)["question"]
    assert (q["id"], q["low"], q["high"]) == ("002", 3, 4)
    assert q["affected"] == ["001", "003", "004", "005"]
    assert sorted(c["ids"] for c in q["choices"]) == [q["affected"], ["003", "004", "005"]]


def test_only_undecided_rows_and_no_implicit_example():
    trial = menu(series("12")[1], ["012"])
    trial.update(undoable_ids=["004", "005", "006"], previous_batch_ids=["006"], excluded_ids=["007"])
    result = query(
        trial,
        selections=[selected(trial, "002")],
        manual_ids=["002"],
        held_ids=["001"],
        excluded_ids=["003"],
        undo_ids=["004"],
    )
    q = result["question"]
    assert result["remaining"] == 4
    assert q["id"] == "008" and q["low"] == q["high"] == 3
    assert q["affected"] == ["009", "010", "011"]


def test_existing_examples_protect_solved_rows_but_can_be_refined():
    trial = mixed("CCO", "CCO", "CCOC", "CCOC", "CCOC")
    params = dict(selections=[selected(trial, "001")], manual_ids=["001"], example_ids=["001"])
    q = query(trial, **params)["question"]
    assert q["id"] == "003" and q["affected"] == ["004", "005"]
    assert q["low"] == 0 and q["high"] == 2
    assert len(q["choices"]) == 3
    assert query(trial, **params, held_ids=["003", "004", "005"])["question"] is None
    assert query(trial, **params, instruction="R1仅亚甲基")["question"] is None


def test_conflicting_or_invalid_lesson_cannot_become_a_question():
    trial = mixed("CCO", "CCO", "CCO", "CCO")
    assert (
        query(
            trial,
            selections=[selected(trial, "001"), selected(trial, "002", 1)],
            example_ids=["001", "002"],
            manual_ids=["001", "002"],
        )["question"]
        is None
    )
    with pytest.raises(Stage1Conflict):
        query(trial, selections=[selected(trial, "001")], learned_ids=["001"], example_ids=["001"])
    with pytest.raises(Stage1Conflict):
        query(trial, held_ids=["003", "003"])


@pytest.mark.parametrize("instruction", ["R1仅亚甲基", "R99仅亚甲基", "请帮忙考虑一下", "除001外R1仅亚甲基"])
def test_solved_or_unsupported_text_never_generates_another_question(instruction):
    assert query(mixed("CCO", "CCO", "CCO"), instruction=instruction)["question"] is None


def test_ignore_unknown_or_unrepeatable_boundaries():
    assert query(mixed("CCO"))["question"] is None
    # A terminal methyl remains unique, the two internal C-C bonds do not.
    q = query(mixed("CCCC", "CCCC", "CCCC"))["question"]
    assert sorted(c["count"] for c in q["choices"]) == [0, 0, 2]
    assert query(mixed(*(["CCOCCOCCO"] * 3)))["question"] is None
    trial = mixed("CCO", "CCO", "CCO")
    trial["cut_ids"] = []
    assert query(trial)["question"] is None
    trial["reviewed_cut_ids"] = ["001", "002"]
    assert query(trial)["question"]["affected"] == ["002"]


def test_budget_counts_whole_menus_and_never_misses_the_existing_example(monkeypatch):
    trial = mixed("CCO", "CCO", "CCO", "CCO")
    monkeypatch.setattr(engine, "MAX_OPTIONS", 5)
    response = query(trial)
    assert response["partial"] and response["checked"] == 2 and response["remaining"] == 4
    assert response["question"]["affected"] == ["002"]
    response = query(trial, selections=[selected(trial, "004")], manual_ids=["004"], example_ids=["004"])
    assert response["partial"] and response["question"] is None
    monkeypatch.setattr(engine, "MAX_SECONDS", 0)
    response = query(trial)
    assert response["partial"] and response["checked"] == 0 and response["question"] is None


def test_cancel_before_expensive_analysis(monkeypatch):
    trial = mixed("CCO", "CCO")

    def stop():
        raise engine.ai_preview.PreviewCancelled()

    monkeypatch.setattr(engine.ai_preview, "checkpoint", stop)
    monkeypatch.setattr(engine, "measure_options", lambda *a, **k: pytest.fail("cancelled"))
    with pytest.raises(engine.ai_preview.PreviewCancelled):
        query(trial)


def test_same_min_and_max_prefer_an_answer_that_changes_another_rows_choice():
    # 001 and 003 both reach 0..2 rows. Only 003 gives two different
    # predictions for 001. It wins even with a larger menu and a later ID.
    q = query(mixed("CCO", "CCOCO", "CCON"))["question"]
    assert q["id"] == "003" and q["low"] == 0 and q["high"] == 2
    assert sorted(c["ids"] for c in q["choices"]) == [[], ["001"], ["001", "002"]]


def test_incomplete_menu_is_never_counted_as_a_unique_hit(monkeypatch):
    original = engine.measure_options

    def incomplete(*args, **kwargs):
        rows = original(*args, **kwargs)
        rows["001"][1].pop("O1")
        return rows

    monkeypatch.setattr(engine, "measure_options", incomplete)
    answer = query(mixed("CCO", "CCO", "CCO"))
    assert answer["partial"] and answer["checked"] == 2
    assert answer["question"]["id"] == "002"
    assert answer["question"]["affected"] == ["003"]


def test_identical_complete_menus_share_measurements_only_within_a_request(monkeypatch):
    from markush.substituents.matching import cut_rules

    trial = menu(["Fc1cc(CCO)ccc1Cl"] * 42)
    measured, boundaries = [], []
    facts, boundary = cut_rules.segment_facts, engine.lesson_boundary

    def measure(*args):
        measured.append(args[1])
        return facts(*args)

    def trace(*args):
        boundaries.append(args[1])
        return boundary(*args)

    monkeypatch.setattr(cut_rules, "segment_facts", measure)
    monkeypatch.setattr(engine, "lesson_boundary", trace)
    assert query(trial)["question"]["low"] == 41
    assert len(measured) == len(boundaries) == 2
    assert query(trial, held_ids=["001"])["question"]["low"] == 40
    assert len(measured) == len(boundaries) == 4


def test_inapplicable_states_reuse_the_lesson_input_guard():
    trial = mixed("CCO", "CCO")
    with pytest.raises(Stage1Conflict):
        query(trial, lock=True)
    with pytest.raises(Stage1Conflict):
        query(dict(trial, network=dict(blocked=True)))
    with pytest.raises(Stage1Conflict):
        query(dict(trial, positions=True))


def test_legacy_client_cannot_teach_a_held_row():
    trial = mixed("CCO", "CCO", "CCO")
    with pytest.raises(Stage1Conflict):
        query(trial, selections=[selected(trial, "001")], example_ids=["001"], held_ids=["001"])
