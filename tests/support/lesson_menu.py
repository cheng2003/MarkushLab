"""Synthetic real-menu fixtures for guided and legacy drawing lessons."""

from markush.cut_rules import segment_facts
from tests.support.drawing_batch import BASE

CORE = BASE.format("[*:17][*:4][*:33]")
TAILS = [
    "OCCc2ccccc2",
    "OCCCc2ccc(C)cc2",
    "OCCCCc2ccc(F)cc2",
    "OCCc2ccc(Cl)cc2",
    "NCCc2ccccc2",
    "OCCOCCc2ccccc2",
]


def choice(t, key, start="仅醚氧", end="从环碳起"):
    (f,) = [f for f in t["families"] if key in f["ids"]]
    options = []
    for option in f["options"]:
        facts = segment_facts(t["core"], option["assignments"][key])
        if start in facts["R17"] and end in facts["R33"] and "直链亚烷基" in facts["R4"]:
            options.append(option["key"])
    return dict(family=f["key"], option=options[0], ids=[key])
