"""Independent, deliberately narrow feasibility checks. No application algorithm imports these."""
from itertools import product

import pytest
from rdkit import Chem

from markush.assignment_trace import input_assignment_trace
from markush.chemistry import import_csv, normalize_markush_smiles, rebuild
from markush.drawing_scratch import job_payload
from markush.stage1_drawing import catalog
from review_examples import PAIR, TAILS, series, table


def trial_for(core, values):
    rows = import_csv(table(values).encode(), retain_unspecified=True)
    group = dict(core=normalize_markush_smiles(core), x_sites=None, atom_choices=None)
    trial = catalog(job_payload(group, None, False, "", rows, dict(history={}, protected=[])))
    return group, rows, trial


def reverse(smiles):
    mol = Chem.MolFromSmiles(smiles)
    return Chem.MolToSmiles(Chem.RenumberAtoms(mol, list(reversed(range(mol.GetNumAtoms())))),
                            isomericSmiles=True, canonical=False)


def allocations(trial):
    result = {k: [terms] for k, terms in trial["auto"].items()}
    for family in trial["families"]:
        for key in family["ids"]:
            result[key] = [o["assignments"][key] for o in family["options"]]
    return result


def projection(group, record, parts):
    assigned = dict(group, assignments={record["id"]: parts}, name="synthetic")
    result = input_assignment_trace(record, dict(groups=[assigned]))
    assert result["status"] == "rebuilt"
    terms = result["assignments"][0]["terms"]
    assert all(t["alignment"] == "unique" for t in terms)
    return {tuple(t["slots"]): t for t in terms}


def local_pairs(value, n, *, pinned=()):
    """Only F/Cl siblings on a known unique linear scaffold, with no labels, pins or stereo."""
    mol = Chem.MolFromSmiles(value)
    if pinned or any(a.GetChiralTag() or a.GetIsotope() or a.GetAtomMapNum() for a in mol.GetAtoms()):
        raise ValueError("Outside probe domain")
    matches = mol.GetSubstructMatches(Chem.MolFromSmiles("N" + "C" * n + "C#N"), uniquify=False)
    if len(matches) != 1:
        raise ValueError("Scaffold must be unique")
    backbone, = matches
    for i, index in enumerate(backbone[1:-2]):
        anchor = mol.GetAtomWithIdx(index)
        atoms = [a for a in anchor.GetNeighbors() if a.GetIdx() not in backbone]
        if (sorted(a.GetSymbol() for a in atoms) != ["Cl", "F"] or
                any(a.GetDegree() != 1 or a.GetFormalCharge() for a in atoms)):
            raise ValueError("Requires independent terminal F and Cl")
        # Canonicalize the local two-element set BEFORE multiplying across sites.
        entries = sorted(a.GetSymbol() for a in atoms)
        yield tuple(f"{s}[*:{2*i+j+1}]" for j, s in enumerate(entries))


@pytest.mark.parametrize("n", [5, 6, 7])
def test_local_equivalence_precedes_full_enumeration(n):
    core, (value,) = series(str(n))
    target = Chem.MolToSmiles(Chem.MolFromSmiles(value))
    pairs = list(local_pairs(value, n))
    assert len(pairs) == n and pairs == list(local_pairs(reverse(value), n))
    canonical = tuple(term for pair in pairs for term in pair)
    assert rebuild(core, list(canonical)) == target
    # Exhaustive oracle is used only to challenge the prototype, not to obtain its answer.
    exhaustive = set()
    for swaps in product((0, 1), repeat=n):
        assignment = tuple(f"{('F', 'Cl')[s ^ j]}[*:{2*i+j+1}]" for i, s in enumerate(swaps) for j in (0, 1))
        assert rebuild(core, list(assignment)) == target
        exhaustive.add(assignment)
    assert len(exhaustive) == 2**n and canonical in exhaustive


def test_local_probe_refuses_unsupported_pairs():
    for value, pins in [("N[C@](F)(Cl)C#N", ()), ("NC(F)(Cl)C#N", (1,)), ("NC1(CC1)C#N", ())]:
        with pytest.raises(ValueError):
            list(local_pairs(value, 1, pinned=pins))


def ring_signature(record, term):
    """Orient R6 and R7 independently by the amino and nitrile ends of this test scaffold."""
    mol = Chem.MolFromSmiles(record["raw"])
    (left, right) = term["attachment_atoms"]
    if not mol.GetBondBetweenAtoms(left, right):
        return None
    if not any(a.GetAtomicNum() == 7 for a in mol.GetAtomWithIdx(left).GetNeighbors()):
        left, right = right, left
    assert any(a.GetAtomicNum() == 7 for a in mol.GetAtomWithIdx(left).GetNeighbors())
    nitriles = mol.GetSubstructMatches(Chem.MolFromSmarts("[C]-C#N"))
    assert any(match[0] == right for match in nitriles)
    opened = Chem.RWMol(mol)
    opened.RemoveBond(left, right)
    path = Chem.GetShortestPath(opened, left, right)
    assert set(path[1:-1]) == set(term["atom_indices"])
    centers = dict(Chem.FindMolChiralCenters(mol, includeUnassigned=True, useLegacyImplementation=False))
    return ("".join(mol.GetAtomWithIdx(i).GetSymbol() for i in path[1:-1]),
            centers.get(left), centers.get(right))


def test_adjacent_ring_orientation_and_original_stereocenters():
    core, values = series("adjacent")
    def read(inputs):
        group, rows, trial = trial_for(core, inputs)
        return [ring_signature(row, projection(group, row, trial["auto"][row["id"]])[("R6", "R7")])
                for row in rows]
    signatures = read(values)
    assert signatures == read(list(map(reverse, values)))
    assert [s[0] for s in signatures] == ["OCC", "CCO", "CCC", "OCC", "OCC"]
    assert {signatures[3][1], signatures[4][1]} == {"R", "S"}
    assert signatures[3][2] == signatures[4][2] and signatures[3][2] in ("R", "S")
    group, (row,), trial = trial_for(*series("nonadjacent"))
    assert ring_signature(row, projection(group, row, trial["auto"][row["id"]])[("R6", "R7")]) is None


def chain_mapping(record, terms):
    """Identify the original three-atom target by a separate query against the raw input."""
    mol = Chem.MolFromSmiles(record["raw"])
    hits = mol.GetSubstructMatches(Chem.MolFromSmarts("Fc1cc([!#1]~[!#1]~[!#1])ccc1[*]"))
    hit, = hits
    target = hit[4:7]
    first, last = (tuple(terms[(site,)]["atom_indices"]) for site in ("R1", "R2"))
    n = len(first)
    assert n in (1, 2)
    assert set(first) == set(target[:n]) and set(last) == set(target[n:])
    assert hit[3] in terms[("R1",)]["attachment_atoms"]
    assert target[n-1] in terms[("R2",)]["attachment_atoms"]
    assert set(terms[("R3",)]["atom_indices"]) == set(range(mol.GetNumAtoms())) - set(hit[:10])
    bond = mol.GetBondBetweenAtoms(target[n-1], target[n])
    assert bond.GetIdx() in terms[("R1",)]["bond_indices"] and bond.GetIdx() in terms[("R2",)]["bond_indices"]
    # Encode order from the labelled anchor. Atom numbers and the remote substituent are irrelevant.
    signature = tuple((mol.GetAtomWithIdx(i).GetSymbol(), mol.GetAtomWithIdx(i).GetIsotope()) for i in target)
    return signature, n, bond.GetIdx()


def check_targets(values, expected):
    group, rows, trial = trial_for(PAIR, values)
    options = allocations(trial)
    signatures = {}
    for record, tail in zip(rows, expected, strict=True):
        cuts = [chain_mapping(record, projection(group, record, parts)) for parts in options[record["id"]]]
        assert sorted(c[1] for c in cuts) == [1, 2]
        assert len({c[2] for c in cuts}) == 2
        assert cuts[0][0] == cuts[1][0] == tuple((a.GetSymbol(), a.GetIsotope())
                                                for a in Chem.MolFromSmiles(tail).GetAtoms())
        signatures.setdefault(cuts[0][0], set()).add(tail)
    assert len(signatures) == len(set(expected)) and all(len(v) == 1 for v in signatures.values())
    return signatures


def test_independent_target_ownership_for_400_rows_and_both_cuts():
    _, values = series("400")
    check_targets(values, [TAILS[i % len(TAILS)] for i in range(400)])


def test_remote_change_reordered_input_and_near_miss_fragments():
    # Fresh holdout cases use remote groups absent from the 400 and a labelled carbon.
    examples = list(product(("CCO", "OCC", "CCN", "C[13CH2]O"), ("Br", "C(F)(F)F", "C#CC")))
    values = [f"Fc1cc({tail})ccc1{other}" for tail, other in examples]
    tails = [tail for tail, _ in examples]
    signatures = check_targets(values, tails)
    assert signatures == check_targets([reverse(s) for s in values[::-1]], tails[::-1])


def test_blank_fragment_image_is_a_render_error_not_missing_candidates(monkeypatch):
    from io import BytesIO
    from PIL import Image
    from markush import export

    blank = BytesIO()
    Image.new("RGB", (300, 200), "white").save(blank, format="PNG")
    molecule = Chem.MolFromSmiles("OCC[*:1]")
    assert export.render_structure_png(molecule, 300, 200, inline_fragment=True, substituent=True)[0]
    monkeypatch.setattr(export, "_draw_structure", lambda *args: blank.getvalue())
    with pytest.raises(export.DraftRenderingError, match="取代基未能绘制"):
        export.render_structure_png(molecule, 300, 200, inline_fragment=True, substituent=True)


def test_remote_and_bridge_can_only_permute_free_siblings():
    # Compare every option to the intended anchored substituents. Different real cuts
    # remain distinct even if every single option reconstructs the molecule.
    group, rows, trial = trial_for(*series("bridge"))
    options = allocations(trial)
    for row in rows:
        for parts in options[row["id"]]:
            assert rebuild(group["core"], parts, input_key=row["key"]) == row["key"]
            for ports, expected in [((4, 5), ["Cl", "F"]),
                                    ((6, 7), ["C", "CC" if "(CC)" in row["raw"] else "C"])]:
                siblings = [part.split("[*:")[0] for part in parts
                            if any(part.endswith(f"[*:{n}]") for n in ports)]
                assert sorted(siblings) == expected
            bridge, = [p for p in parts if p.startswith("R13=")]
            assert bridge[4] == ("S" if "S" in row["raw"] else "O")
    group, rows, trial = trial_for(*series("remote"))
    options = allocations(trial)
    for row, required in zip(rows, [2, 3, 3, 3, 2, 2], strict=True):
        cuts = set()
        for parts in options[row["id"]]:
            assert rebuild(group["core"], parts, input_key=row["key"]) == row["key"]
            cuts.add(tuple(sorted(p for p in parts if p.startswith(("R1=", "R2=")))))
        assert len(cuts) == required
