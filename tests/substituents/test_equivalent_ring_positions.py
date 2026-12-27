"""A single joint value may have two equivalent, independently traceable placements."""

from copy import deepcopy
from io import BytesIO
from zipfile import ZipFile

import pytest
from docx import Document
from rdkit import Chem

from markush.chemistry import molecule
from markush.substituents.drawing.catalog import catalog
from markush.substituents.fragments.choices import build_book
from markush.substituents.matching.site_equivalence import collapse, preview_terms
from markush.exports.chemdraw import read_cdx_stream
from markush.substituents.review.assignment_trace import input_assignment_trace
from markush.substituents.review.matrix import StaleReview, review_data
from tests.support.variable_attachment import formula, ring_rule
from tests.support import stage_01
from tests.support.drawing_review_probes import reverse
from tests.support.fragment_networks import dataset
from tests.support.review_examples import table
from tests.support.stage1_drawing import good, save, setup, start

project_client = stage_01.project_client
CORE = "ClCCN([*:6])C[*:7]"
SAMPLES = ["ClCCN1CCC1", "ClCCN1CCCC1", "ClCCN1CCOCC1", "ClCCN1CCCCCC1"]


@pytest.mark.parametrize("flipped", [False, True])
def test_equivalent_positions_are_complete_without_a_preferred_atom(flipped):
    values = [reverse(v) for v in SAMPLES[::-1]] if flipped else SAMPLES
    data = dataset(CORE, values)
    t = catalog(data)
    assert len(t["auto"]) == len(values) and not t["families"] and not t["pending"]
    book = build_book(data, t)
    assert not book["unresolved"] and not book["fragments"]
    rows = {r["id"]: r for item in book["gallery"] for r in item["rows"]}
    for record in data["records"]:
        key = record["id"]
        mol = molecule(record["raw"])
        (ring,) = mol.GetRingInfo().AtomRings()
        (root,) = [i for i in ring if mol.GetAtomWithIdx(i).GetDegree() == 3]
        neighbors = {a.GetIdx() for a in mol.GetAtomWithIdx(root).GetNeighbors() if a.GetIdx() in ring}
        (term,) = preview_terms(record, data["formula"], t["auto"][key])
        assert term["alignment"] == "equivalent" and term["equivalence_reason"] == "adjacent_ring"
        assert "atom_indices" not in term and "attachment_by_slot" not in term
        examples = term["mapping_examples"]
        assert term["mapping_count"] == len(examples) == 2
        assert {e["attachment_by_slot"]["R7"] for e in examples} == neighbors
        for e in examples:
            other = e["attachment_by_slot"]["R7"]
            assert e["attachment_by_slot"]["R6"] == root
            assert set(e["atom_indices"]) == set(ring) - {root, other}
            for s, idx in e["attachment_by_slot"].items():
                bond = mol.GetBondBetweenAtoms(idx, e["fragment_by_slot"][s])
                assert bond.GetIdx() == e["bond_by_slot"][s] and bond.GetIdx() in e["bond_indices"]
        r = rows[key]
        assert r["ring"]["kind"] == "adjacent"
        assert len(r["equivalent_maps"]) == 2
        assert {tuple(p["anchor"] for p in m["ports"]) for m in r["equivalent_maps"]} == {
            (root, j) for j in neighbors
        }


@pytest.mark.parametrize(
    "drawing,key,labels",
    [
        (CORE, "0/R6+R7", ["R6", "R7"]),
        ("ClCCN([环A])C[环B]", "0/R1+R2", ["环A", "环B"]),
    ],
)
def test_symmetric_ring_is_joint_after_reopen_and_both_word_exports(project_client, drawing, key, labels):
    c, root, _, path = setup(project_client, table(SAMPLES).encode())
    body, t = start(c, root, path, None, drawing)
    assert len(t["auto"]) == len(SAMPLES)
    head = save(c, path, body)
    url = root + "/revisions/" + head + "/workspace/variables"
    packet = good(c.get(url))
    assert packet == good(c.get(url))
    saved = good(c.get(root + "/revisions/" + head + "/drawing-fragments?diagrams=true"))
    sources = [r for item in saved["formulas"][0]["gallery"] for r in item["rows"]]
    assert len(sources) == len(SAMPLES)
    assert all(len(r["equivalent_maps"]) == 2 and r["ring"]["kind"] == "adjacent" for r in sources)
    (column,) = packet["variables"]
    assert column["key"] == key and len(column["values"]) == len(SAMPLES)
    for row in packet["rows"]:
        assert row["rebuilt"] and row["status"] == "verified"
        (cell,) = row["cells"][column["key"]]
        assert not cell["atoms"] and not cell["attachments"]
        assert len(cell["mapping_examples"]) == 2 and cell["alignment"] == "equivalent"
    for actual in (False, True):
        resp = c.post(
            url + "/word",
            json=dict(digest=packet["digest"], variables=[column["key"]], actual=actual, editable=True),
        )
        assert resp.status_code == 200, resp.text[:200]
        text = "\n".join(p.text for p in Document(BytesIO(resp.content)).paragraphs)
        assert text.count("两种等价定位") == len(SAMPLES)
        for label in labels:
            assert text.count(label + " → 原子") == 2 * len(SAMPLES)
        with ZipFile(BytesIO(resp.content)) as z:
            bins = [z.read(n) for n in z.namelist() if n.endswith(".bin")]
        assert len(bins) == len(SAMPLES)
        for buf, val in zip(bins, column["values"], strict=True):
            params = Chem.CDXMLParserParams()
            params.format = Chem.CDXMLFormat.CDX
            (graph,) = Chem.MolsFromCDXML(read_cdx_stream(buf), params)
            (port,) = [a for a in graph.GetAtoms() if not a.GetAtomicNum()]
            port.SetAtomMapNum(1)
            assert graph.GetRingInfo().NumRings() == 1
            original = molecule(SAMPLES[int(val["ids"][0]) - 1])
            rebuilt = Chem.molzip(graph, molecule("ClCC[*:1]"))
            Chem.SanitizeMol(rebuilt)
            assert Chem.MolToSmiles(rebuilt) == Chem.MolToSmiles(original)


def test_only_proven_same_ring_can_skip_confirmation():
    data = dataset(CORE, ["ClCCN1CCOC1", "ClCCN1CC[13CH2]C1", "ClCCN1[C@H](F)CCC1"])
    t = catalog(data)
    for row in data["records"]:
        for f in t["families"]:
            if row["id"] not in f["ids"]:
                continue
            for opt in f["options"]:
                assert all(
                    term.get("equivalence_reason") != "adjacent_ring"
                    for term in preview_terms(row, data["formula"], opt["assignments"][row["id"]])
                )
    assert "001" not in t["auto"] and "002" not in t["auto"]
    assert not catalog(dataset("ClCCN([*:6])CC[*:7]", SAMPLES[1:2]))["rings"]


def test_protected_history_or_unfinished_search_does_not_promote_a_single_option():
    data = dataset(CORE, SAMPLES[1:2])
    key = "001"
    raw = catalog(data, keep_equivalent_choices=True)
    (f,) = raw["families"]
    (opt,) = f["options"]
    parts = opt["assignments"][key]
    for restriction, extra, kwargs in [
        ({"pins": [{"atoms": [3]}]}, {}, {}),
        ({"sub_definitions": [{"site": 6}]}, {}, {}),
        ({}, {"candidates_truncated": True}, {}),
        ({}, {"code": "search_limited"}, {}),
        ({}, {}, {"protected": {key: {"chosen": parts}}}),
        ({}, {}, {"keep_manual": True}),
        ({}, {}, {"preferred": {key: None}, "require_match": True}),
    ]:
        item = {"options": [parts], "code": "ambiguous_assignment", **extra}
        pending = {key: deepcopy(item)}
        auto = {}
        collapse({**data["formula"], **restriction}, data["records"], auto, pending, **kwargs)
        assert key in pending and not auto


def test_joint_gallery_keeps_the_same_ring_across_other_cuts_and_multiple_positions():
    core = "Fc1cc(N([*:6])C[*:7])ccc1[*:9][*:10]"
    data = dataset(
        core, ["Fc1cc(N2CCCC2)ccc1CCO", "Fc1cc(N2CCCC2)cc(CCO)c1"], positions=ring_rule(formula(core))
    )
    trial = catalog(data)
    assert not trial["auto"] and len(trial["families"]) == 2
    book = build_book(data, trial)
    assert len(book["fragments"]) == 2
    for f in book["fragments"]:
        assert f["sites"] == ["R9", "R10"] and len(f["cuts"]) == 2
        assert all(c["options_by_id"] for c in f["cuts"])
    joint = [r for g in book["gallery"] if g["topology"] == "joint" for r in g["rows"]]
    assert len(joint) == 2
    for row in joint:
        assert len(row["equivalent_maps"]) == 2
        assert molecule(row["ring"]["figure"]).GetRingInfo().NumRings() == 1
    family = trial["families"][0]
    (key,) = family["ids"]
    first = family["options"][0]
    first["ring_variants"] = deepcopy(first["ring_variants"])
    variants = first["ring_variants"][key]
    next(iter(variants.values()))["figure"] = "C1CC1"
    updated = build_book(data, trial)
    assert all(
        "ring" not in r
        for g in updated["gallery"]
        if g["topology"] == "joint"
        for r in g["rows"]
        if r["id"] == key
    )


def test_changed_source_bond_cannot_be_used_for_a_joint_value():
    data = dataset(CORE, SAMPLES[1:2])
    (row,) = data["records"]
    rules = dict(groups=[dict(data["formula"], name="test", assignments=catalog(data)["auto"])])
    trace = dict(input_assignment_trace(row, rules), id=row["id"], line=row["line"])
    result = dict(validation=dict(rows=[trace], issues=[]), verified_ids=[row["id"]])
    assert review_data([row], rules, result, [])["rows"][0]["rebuilt"]
    term = trace["assignments"][0]["terms"][0]
    ports = term["mapping_examples"][0]["bond_by_slot"]
    ports["R6"], ports["R7"] = ports["R7"], ports["R6"]
    with pytest.raises(StaleReview):
        review_data([row], rules, result, [])
