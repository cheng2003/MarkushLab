"""Explicit positive, negative, ambiguous and held choices on complete menus."""

import pytest

from markush.chemistry import import_csv, normalize_markush_smiles
from markush.contracts import DrawingLesson
from markush.substituents.drawing.catalog import catalog
from markush.substituents.drawing.scratch import job_payload
from markush.substituents.drawing.lesson import learn
from tests.support.lesson_menu import CORE, TAILS, choice
from tests.support.drawing_batch import csv


def make_lesson_batch():
    tails = [*TAILS, "NCCc2ccc(F)cc2", "NCCc2ccc(Cl)cc2"]
    records = import_csv(csv(tails), retain_unspecified=True)
    group = dict(core=normalize_markush_smiles(CORE), x_sites=None, atom_choices=None)
    trial = catalog(job_payload(group, None, False, "", records, dict(history={}, protected=[])))
    return trial, records


@pytest.fixture(scope="module", name="batch")
def synthetic_menu():
    return make_lesson_batch()


def analyze(batch, text, seeds=(), **opts):
    trial, records = batch
    examples = [choice(trial, k, "仅氮" if k in ("M4", "M6", "M7") else "仅醚氧") for k in seeds]
    body = DrawingLesson(
        job_id="example",
        expected_head=None,
        instruction=text,
        selections=examples,
        manual_ids=seeds,
        example_ids=seeds,
        **opts,
    )
    return learn("test", None, records, None, {}, [], trial, body, lambda: True)


def test_explicit_paired_lengths_and_veto(batch):
    result = analyze(batch, "R17、R4 按示范的重原子数", ["M0", "M4"], held_ids=["M3"], excluded_ids=["M7"])
    assert "M6" in result["ids"] and not set(result["ids"]).intersection(["M3", "M7", "M0", "M4"])
    assert "M6" not in analyze(batch, "R17、R4按示范的重原子数，R17排除氮", ["M0", "M4"]).get("ids", ())
    assert not analyze(batch, "R17、R4按示范的重原子数", ["M0"]).get("picks")


def test_explicit_facts_have_to_reproduce_every_example(batch):
    result = analyze(batch, "R17、R4各留一个重原子，R17排除氮")
    assert result["ids"] and not set(result["ids"]) & {"M4", "M6", "M7"}
    assert not analyze(batch, "R17、R4各留一个重原子", ["M0", "M4"]).get("picks")
    assert not analyze(batch, "R17各留一个重原子").get("picks")
    assert not analyze(batch, "R17、R4留一个重原子").get("picks")


def test_distinct_boundary_classes_must_be_requested_and_checked(batch):
    assert not analyze(batch, "", ["M0", "M4"]).get("picks")
    result = analyze(batch, "按示范分组", ["M0", "M4"], held_ids=["M3"])
    assert set(result["ids"]) == {"M1", "M2", "M6", "M7"}
    assert not analyze(batch, "按示范分组，R17不含氮", ["M0", "M4"]).get("picks")


def test_example_tuples_do_not_create_unseen_cross_products():
    from markush.substituents.drawing.conditional import compile_rule, parse_request

    def facts(a, b):
        return {"R1": {f"重原子数{a}"}, "R2": {f"重原子数{b}"}}

    rows = {"A": ("f", {"a": facts(1, 2)}), "B": ("g", {"b": facts(2, 1)})}
    accept, _ = compile_rule(
        parse_request("R1、R2按示范的重原子数"),
        rows,
        {"A": "a", "B": "b"},
        {"R1": "R1", "R2": "R2"},
        None,
        None,
        None,
    )
    assert accept("C", "c", facts(2, 1))
    assert not accept("C", "c", facts(2, 2))


@pytest.mark.parametrize(
    "extra", ["，R88排除氮", "，不包括芳环", "，R17排除氮或氧", "，R4只带氟", "，R4按示范的重原子数"]
)
def test_unverifiable_restrictions_never_disappear(batch, extra):
    assert not analyze(batch, "R17、R4各留一个重原子" + extra).get("picks")


def test_length_question_only_asks_about_distinct_menus():
    from markush.substituents.drawing.conditional import length_question, decision_shapes

    def terms(a, b, c):
        return {s: {f"重原子数{n}"} for s, n in zip(["R1", "R2", "R3"], [a, b, c])}

    rows = {
        str(i): ("f", {"x": terms(1, 1, i), "y": terms(2, 1, i - 1), "z": terms(1, 2, i - 1)}) for i in [3, 4]
    }
    labels = {"R1": "A", "R2": "B", "R3": "C"}
    assert length_question(rows, decision_shapes(rows), labels) is None
    labels = {"R1": "A1", "R2": "B2", "R3": "C3"}
    hint = length_question(rows, decision_shapes(rows), labels)
    assert hint == dict(first="3", count=2, instruction="A1、B2各留一个重原子")
    rows["4"] = rows["3"]
    assert length_question(rows, decision_shapes(rows), labels) is None


@pytest.mark.parametrize(
    "text",
    [
        "R1 7、R4各留一个重原子",
        "R17、R4各留1　2个重原子",
        "R17、R4各留一个重原子，R1 7不含氮",
        "R 17、R4各留一个重原子",
        "按示范分组，R1 7不含氮",
        "按 示范分组，R1 7不含氮",
        "R1 7、R4各留一个重 原子",
        "R17、R4各留1 2个重　原子",
    ],
)
def test_split_numbers_are_not_repaired(text):
    from markush.substituents.drawing.conditional import parse_request

    with pytest.raises(ValueError):
        parse_request(text)
