"""Independently specified display examples. No real structures or user records."""

import itertools
import random

import pytest
from rdkit import Chem

from markush.chem import depiction
from markush.chem.inputs import molecule
from markush.substituents import notation
from markush.substituents.review.terms import connection_directions, value_text


@pytest.mark.parametrize(
    "middle, expected",
    [
        ("C", "CH₂"),
        ("N", "NH"),
        ("O", "O"),
        ("S", "S"),
        ("=N", "N"),
        ("=C", "CH"),
        ("#C", "C"),
        ("=C=", "C"),
        ("=C(F)", "C(F)"),
        ("=C(C)", "C(CH₃)"),
        ("N(C)", "N(CH₃)"),
        ("N(CC)", "N(CH₂CH₃)"),
        ("C(Cl)", "CH(Cl)"),
        ("C(Br)(F)", "C(Br)(F)"),
        ("C(F)(F)", "C(F)₂"),
        ("=C(OC)", "C(OCH₃)"),
        ("=C(C(F)(F)F)", "C(CF₃)"),
        ("C(=O)", "C(=O)"),
        ("CC", None),
        ("NC", None),
        ("COC", None),
        ("C1CC1", None),
        ("C(c1ccccc1)", None),
        ("[C@H](F)", None),
        ("[N+](C)(C)", None),
        ("[13CH2]", None),
        ("[C]", None),
        ("N(CCCCCC)", None),
        ("C([2H])", None),
        ("C(C#N)", None),
        ("C([*:19])", None),
        ("", None),
        ("=", None),
        ("C.C", None),
    ],
)
def test_single_center_or_figure(middle, expected):
    src = f"[*:4]{middle}[*:73]"
    fragment = molecule(src)
    assert fragment is not None
    before = Chem.MolToCXSmiles(fragment)
    # Vary the two maps and the root atom without using the system under test as an oracle.
    rng = random.Random(7301)
    for first, last in [(7, 1), (2, 304)]:
        fragment = molecule(src.replace(":4]", f":{first}]").replace(":73]", f":{last}]"))
        for root in rng.sample(range(fragment.GetNumAtoms()), min(3, fragment.GetNumAtoms())):
            value = Chem.MolToSmiles(fragment, rootedAtAtom=root, canonical=False)
            assert notation.short_skeletal_name(value) == expected
    assert Chem.MolToCXSmiles(molecule(src)) == before


def test_generated_branches_with_independent_expectations():
    for (bond, atom, text), (arm, branch) in itertools.product(
        [("=", "C", "C"), ("-", "C", "CH"), ("-", "N", "N")],
        [
            ("O", "OH"),
            ("S", "SH"),
            ("N", "NH₂"),
            ("F", "F"),
            ("Br", "Br"),
            ("C", "CH₃"),
            ("CC", "CH₂CH₃"),
            ("CCC", "CH₂CH₂CH₃"),
            ("OC", "OCH₃"),
        ],
    ):
        assert notation.short_skeletal_name(f"[*:999]{bond}{atom}({arm})[*:7]") == f"{text}({branch})"


def test_review_text_keeps_real_term_and_endpoint_ids():
    term = dict(kind="fragment", slots=["R9"], term="R9=C(=[*:1])[*:2]", value="C(=[*:1])[*:2]")
    original = dict(term)
    assert value_text(term) == "CH"
    assert connection_directions(term, {1: "U", 2: "V"}, {}) == ((1, 2), "")
    assert term == original
    assert value_text(dict(term, ring={"kind": "adjacent"})) is None
    assert notation.short_skeletal_name("[*:1]N[*:2] |$A;;$|") is None


@pytest.mark.parametrize(
    "smiles", ["[*:11]=NC(=O)CC#CC[*:4]", "[*:9]=CC/C=C\\Cl", "[*:1]=CC[C@H](F)c1ccccc1", "[*:1]#CCN"]
)
def test_drawing_projects_only_real_external_cuts(smiles):
    original = molecule(smiles)
    before = Chem.MolToCXSmiles(original)
    layout, cuts = depiction.prepare_substituent_depiction(original)
    projected = depiction.cut_bond_display(layout, cuts)
    assert projected is not layout
    assert Chem.MolToCXSmiles(original) == before
    for a, b, c in zip(original.GetAtoms(), layout.GetAtoms(), projected.GetAtoms(), strict=True):
        assert a.GetTotalNumHs() == b.GetTotalNumHs() == c.GetTotalNumHs()
        assert a.GetChiralTag() == c.GetChiralTag()
    for a, b, c in zip(original.GetBonds(), layout.GetBonds(), projected.GetBonds(), strict=True):
        assert a.GetBondType() == b.GetBondType()
        if 0 in (a.GetBeginAtom().GetAtomicNum(), a.GetEndAtom().GetAtomicNum()):
            assert c.GetBondType() == Chem.BondType.SINGLE
        else:
            assert (a.GetStereo(), a.GetBondType(), a.GetIsAromatic(), a.GetBondDir()) == (
                c.GetStereo(),
                c.GetBondType(),
                c.GetIsAromatic(),
                c.GetBondDir(),
            )


def test_direct_bond_and_editable_input_do_not_change():
    mol = molecule("[*:1]=[*:2]")
    layout, cuts = depiction.prepare_substituent_depiction(mol)
    assert depiction.cut_bond_display(layout, cuts).GetBondWithIdx(0).GetBondType() == Chem.BondType.DOUBLE
    block = depiction.draft_figure_molfile(molecule("[*:1]=CCN"), 0, substituent=True)
    assert Chem.MolFromMolBlock(block).GetBondWithIdx(0).GetBondType() == Chem.BondType.DOUBLE


def test_one_atom_between_distinct_anchors_is_not_a_joint_ring():
    from markush.contracts import Revision
    from markush.revisions.validation import stage1_preview
    from markush.substituents.skeletal import trial_labels
    from markush.chemistry import rebuild

    arm, chain = "[*:1]N[*:2]", "[*:1]CO[*:2]"
    for core, expected in [
        ("FC[*:1].ClC[*:2]", "NH"),
        ("FC([*:1])CC([*:2])Cl", "NH"),
        ("FC([*:1])C([*:2])Cl", None),
    ]:
        assignments = {"a": [arm], "b": [chain]}
        trial = dict(core=core, auto={"a": [arm]}, families=[{"options": [{"assignments": {"b": [chain]}}]}])
        labels = trial_labels(trial)
        assert labels.get(arm) == expected and chain not in labels
        original = [rebuild(core, parts) for parts in assignments.values()]
        group = dict(name="S", core=core, assignments=assignments)
        rules = Revision(
            batch_id="demo", stage=1, title="bridge", groups=[group], write_combination_limits=True
        ).model_dump()
        draft = stage1_preview(rules)
        assert draft["text_audit"]["ok"] and draft["local_review"]["count"] == 0
        assert draft["structures"]["S"].get("display_text", {}) == labels
        assert len(draft["fragments"]) == (1 if expected else 2)
        limit = next(b for b in draft["body"] if b.get("role") == "limit")
        if expected:
            info = limit["text_fragments"][expected]
            assert info["smiles"] == arm and info["sites"] == [1, 2] and info["input_ids"] == ["a"]
        else:
            assert not limit.get("text_fragments")
        assert ("NH" in "".join(b.get("text", "") for b in draft["body"])) == bool(expected)
        assert [rebuild(core, parts) for parts in rules["groups"][0]["assignments"].values()] == original


def test_hidden_end_note_still_checks_every_connection():
    term = dict(kind="fragment", slots=["R9"], term="R9=C(=[*:1])[*:2]", value="C(=[*:1])[*:2]")
    layout = {"R9": [dict(port=i, atom_index=i + 1, target="骨架") for i in (1, 3)]}
    assert connection_directions(term, {}, layout) == ([], "连接顺序尚未核实")
    assert value_text(dict(term, slots=["R9", "R2"])) is None


def test_svg_internally_preserves_multiple_bond_and_has_no_extra_h_on_n():
    import re
    from markush.chemistry import svg

    def paths(image, n):
        return len(re.findall(r"class='bond-" + str(n) + " ", image))

    src = "[*:3]=NC(=O)CC[*:8]"
    drawn = svg(src, monochrome=True, substituent=True)
    plain = svg(src, monochrome=True, substituent=False)
    assert paths(plain, 0) == 2 and paths(drawn, 0) == 1
    assert paths(drawn, 2) == paths(plain, 2) == 2
    assert drawn.count("class='atom-1'") == plain.count("class='atom-1'") == 1


@pytest.mark.parametrize("text_first", [True, False])
@pytest.mark.parametrize("linked", [False, True])
def test_identical_fragment_in_different_formulas_has_local_meaning_and_sources(text_first, linked):
    from markush.contracts import Revision
    from markush.revisions.validation import stage1_preview

    fragment = "[*:1]N[*:2]"
    ring = dict(name="Ring", core="FC([*:1])C([*:2])Cl", assignments={"a": [fragment]})
    linear = dict(
        name="Linear",
        core="FC[*:7]CCl" if linked else "FC[*:1].ClC[*:2]",
        assignments={"b": ["R7=" + fragment if linked else fragment]},
    )
    groups = [linear, ring] if text_first else [ring, linear]
    rules = Revision(
        batch_id="demo", stage=1, title="two contexts", groups=groups, write_combination_limits=True
    ).model_dump()
    draft = stage1_preview(rules)
    assert draft["text_audit"]["ok"] and not draft["local_review"]["count"]
    text = [
        b
        for b in draft["body"]
        if b.get("fragment_edit", {}).get("group") == "Linear" and b.get("role") in {"limit", "choice"}
    ]
    assert len(text) == 2 and all("NH" in b["text"] and "片段 A" not in b["text"] for b in text)
    assert next(b["text_fragments"]["NH"]["input_ids"] for b in text if b.get("text_fragments")) == ["b"]
    labels = {r[1]: r[3] for r in draft["structure_review"]["mappings"]}
    assert labels[draft["structures"]["Linear"]["label"]] == "NH"
    assert labels[draft["structures"]["Ring"]["label"]] == "片段 A1"
    (figure,) = draft["fragments"]
    assert figure["input_ids"] == ["a"] and "linked_value" not in figure


@pytest.mark.parametrize("with_choices", [False, True])
@pytest.mark.parametrize("linked", [False, True])
@pytest.mark.parametrize("same_extra", [False, True])
def test_equivalent_spellings_keep_all_local_sources(with_choices, linked, same_extra):
    from markush.contracts import Revision
    from markush.revisions.validation import stage1_preview

    fragment = "[*:1]N[*:2]"
    ring = dict(name="Ring", core="FC([*:1])C([*:2])Cl", assignments={"ring": [fragment]})
    prefix = "R7=" if linked else ""
    linear = dict(
        name="Linear",
        core="FC[*:7]C([*:3])Cl" if linked else "FC[*:1].ClC([*:3])[*:2]",
        assignments={
            "b": [prefix + fragment, "F[*:3]"],
            "c": [prefix + "N([*:1])[*:2]", "F[*:3]" if same_extra else "Cl[*:3]"],
        },
    )
    rules = Revision(
        batch_id="demo",
        stage=1,
        title="equivalent terms",
        groups=[linear, ring],
        write_combination_limits=with_choices,
    ).model_dump()
    draft = stage1_preview(rules)
    assert draft["text_audit"]["ok"] and not draft["local_review"]["count"]
    (figure,) = draft["fragments"]
    assert figure["input_ids"] == ["ring"] and "7" not in figure.get("site_labels", {})
    short = [b["text_fragments"]["NH"] for b in draft["body"] if "NH" in b.get("text_fragments", {})]
    assert len(short) == 1 and short[0]["input_ids"] == ["b", "c"]
