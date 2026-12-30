"""Short substituent names, attachment sites and printed connection directions."""
import re

from rdkit import Chem

from markush.chemistry import fragment_endpoint_order, is_atom_variable, molecule
from .skeletal import bridge_label, short_skeletal_name as short_skeletal_name


SUBSTITUENT_NAMES = {
    "[*]": "不存在",
    "[H][*]": "氢", "[*][H]": "氢", "F[*]": "氟", "[*]F": "氟",
    "Cl[*]": "氯", "[*]Cl": "氯", "Br[*]": "溴", "[*]Br": "溴", "I[*]": "碘", "[*]I": "碘",
    "C[*]": "甲基", "[*]C": "甲基", "CC[*]": "乙基", "[*]CC": "乙基",
    "O[*]": "羟基", "[*]O": "羟基", "CO[*]": "甲氧基", "[*]OC": "甲氧基",
    "CCO[*]": "乙氧基", "[*]OCC": "乙氧基", "FC(F)(F)[*]": "三氟甲基", "[*]C(F)(F)F": "三氟甲基",
}

# Canonical RDKit-normalized short acyclic substituents written directly in Chinese patent prose.
# Ring-containing groups, chiral/E-Z fragments, and charged/isotopic groups stay as drawn figures.
_SHORT_ACYCLIC_TEMPLATES = (
    # Halogens
    ("F[*]", "氟"),
    ("Cl[*]", "氯"),
    ("Br[*]", "溴"),
    ("I[*]", "碘"),
    # C1-C4 acyclic alkyl
    ("C[*]", "甲基"),
    ("CC[*]", "乙基"),
    ("CCC[*]", "正丙基"),
    ("CC(C)[*]", "异丙基"),
    ("CCCC[*]", "正丁基"),
    ("CC(C)C[*]", "异丁基"),
    ("CCC(C)[*]", "仲丁基"),
    ("CC(C)(C)[*]", "叔丁基"),
    # Short unsaturated acyclic
    ("C=C[*]", "乙烯基"),
    ("C#C[*]", "乙炔基"),
    ("C=CC[*]", "烯丙基"),
    # Haloalkyl
    ("FC[*]", "氟甲基"),
    ("FC(F)[*]", "二氟甲基"),
    ("FC(F)(F)[*]", "三氟甲基"),
    ("ClC(Cl)(Cl)[*]", "三氯甲基"),
    ("FC(F)(F)C[*]", "2,2,2-三氟乙基"),
    # Oxygen groups
    ("O[*]", "羟基"),
    ("CO[*]", "甲氧基"),
    ("CCO[*]", "乙氧基"),
    ("CCCO[*]", "正丙氧基"),
    ("CC(C)O[*]", "异丙氧基"),
    ("CC(C)(C)O[*]", "叔丁氧基"),
    ("FC(F)O[*]", "二氟甲氧基"),
    ("FC(F)(F)O[*]", "三氟甲氧基"),
    ("OC[*]", "羟甲基"),
    ("OCC[*]", "2-羟乙基"),
    # Nitrogen groups
    ("N[*]", "氨基"),
    ("CN[*]", "甲氨基"),
    ("CN(C)[*]", "二甲氨基"),
    ("CCN[*]", "乙氨基"),
    ("CCN(CC)[*]", "二乙氨基"),
    ("N#C[*]", "氰基"),
    # Carbonyl / carboxyl / ester / amide
    ("O=C[*]", "甲酰基"),
    ("CC(=O)[*]", "乙酰基"),
    ("O=C(O)[*]", "羧基"),
    ("COC(=O)[*]", "甲氧羰基"),
    ("CCOC(=O)[*]", "乙氧羰基"),
    ("NC(=O)[*]", "氨甲酰基"),
    ("CNC(=O)[*]", "N-甲基氨甲酰基"),
    ("CN(C)C(=O)[*]", "N,N-二甲基氨甲酰基"),
    ("CC(=O)N[*]", "乙酰氨基"),
    # Sulfur groups
    ("S[*]", "巯基"),
    ("CS[*]", "甲硫基"),
    ("CCS[*]", "乙硫基"),
    ("CS(=O)[*]", "甲亚磺酰基"),
    ("CS(=O)(=O)[*]", "甲磺酰基"),
    ("NS(=O)(=O)[*]", "氨磺酰基"),
)

_SHORT_SYMMETRIC_DIVALENT_TEMPLATES = (
    ("[*]C[*]", "亚甲基"),
    ("[*]CC[*]", "亚乙基"),
    ("[*]CCC[*]", "亚丙基"),
    ("[*]CCCC[*]", "亚丁基"),
    ("[*]CCCCC[*]", "亚戊基"),
    ("[*]CCCCCC[*]", "亚己基"),
    ("[*]O[*]", "-O-"),
    ("[*]S[*]", "-S-"),
    ("[*]N[*]", "-NH-"),
    ("[*]C(=O)[*]", "-C(=O)-"),
    ("[*]S(=O)(=O)[*]", "-SO₂-"),
)


def _canonical_fragment_key(smiles, *, attachments=1, allow_nitro=False):
    mol = molecule(smiles)
    if mol is None or mol.GetRingInfo().NumRings() > 0:
        return None
    dummies = [atom for atom in mol.GetAtoms() if atom.GetAtomicNum() == 0]
    if len(dummies) != attachments:
        return None
    if any(dummy.GetDegree() != 1 or dummy.GetBonds()[0].GetBondType() != Chem.BondType.SINGLE for dummy in dummies):
        return None
    for atom in mol.GetAtoms():
        if atom.GetNumRadicalElectrons() or atom.GetIsotope():
            return None
        if atom.GetFormalCharge() and not allow_nitro:
            return None
        if atom.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED:
            return None
    for bond in mol.GetBonds():
        if bond.GetStereo() != Chem.BondStereo.STEREONONE:
            return None
    cleaned = Chem.Mol(mol)
    for atom in cleaned.GetAtoms():
        if atom.GetAtomicNum() == 0:
            atom.SetAtomMapNum(0)
            atom.SetIsotope(0)
            if atom.HasProp("atomLabel"):
                atom.ClearProp("atomLabel")
    return Chem.MolToSmiles(cleaned, isomericSmiles=True, canonical=True)


SHORT_ACYCLIC_NAMES = {
    _canonical_fragment_key(template, attachments=1): name
    for template, name in _SHORT_ACYCLIC_TEMPLATES
}
SHORT_ACYCLIC_NAMES[_canonical_fragment_key("O=[N+]([O-])[*]", attachments=1, allow_nitro=True)] = "硝基"
SHORT_ACYCLIC_NAMES.pop(None, None)

# Keep the historical vocabulary available to older imports, outside rendering.
SHORT_DIVALENT_NAMES = {
    _canonical_fragment_key(template, attachments=2): name
    for template, name in _SHORT_SYMMETRIC_DIVALENT_TEMPLATES
}
SHORT_DIVALENT_NAMES.pop(None, None)


def short_substituent_name(smiles):
    """Return standard Chinese name for a short acyclic monovalent substituent, else None."""
    key = _canonical_fragment_key(smiles, attachments=1)
    if key is not None:
        return SHORT_ACYCLIC_NAMES.get(key)
    nitro_key = _canonical_fragment_key(smiles, attachments=1, allow_nitro=True)
    return SHORT_ACYCLIC_NAMES.get(nitro_key) if nitro_key is not None else None


def short_divalent_name(smiles):
    """Keep the public Word helper on the same rule as the review and prose."""
    return short_skeletal_name(smiles)


def fragment_sites(smiles):
    return tuple(sorted({int(site) for site in re.findall(r"\[(?:\d+)?\*:(\d+)\]", smiles)}))


def fragment_definitions(combinations, fragment_labels=None, *, core=None):
    fragments = {}
    numbered = []
    used = set()
    for smiles in dict.fromkeys(part for combo in combinations for part in combo if not is_atom_variable(part)):
        sites = fragment_sites(smiles)
        name = SUBSTITUENT_NAMES.get(re.sub(r"\[\*:\d+\]", "[*]", smiles))
        if not name and len(sites) == 1:
            name = short_substituent_name(smiles)
        if not name and len(sites) == 2:
            name = bridge_label(smiles, core)
        # Another formula can show this exact path in a joint ring. Its figure
        # number must not replace an unambiguous one-centre label here.
        existing = fragment_labels is not None and smiles in fragment_labels
        if not name or (sites, name) in used or (len(sites) != 2 and existing):
            if fragment_labels is None:
                name = f"片段 A{len(numbered)+1}"
            else:
                name = fragment_labels.setdefault(smiles, f"片段 A{len(fragment_labels)+1}")
            numbered.append((name, smiles))
        used.add((sites, name))
        fragments[smiles] = (sites, name)
    return fragments, numbered


def linked_figure_order(smiles, ports, extra_sites, names):
    """Translate internal joins into the destinations visible on this formula."""
    multiple_anchors = sum(port["atom_index"] is not None for port in ports) > 1
    destinations = {number: names.get(number, f"R{number}") for number in extra_sites}
    for port in ports:
        target = port["target"]
        if multiple_anchors and port["atom_index"] is not None:
            target = f"骨架端点 {port['port']}"
        elif target.startswith("R") and target[1:].isdigit():
            target = names.get(int(target[1:]), target)
        destinations[port["port"]] = target
    order = fragment_endpoint_order(smiles)
    if len(order) != len(destinations) or set(order) != destinations.keys():
        raise ValueError("片段图的波浪线端点与通式不一致。")
    return tuple(destinations[port] for port in order)


def direction_note(order):
    if len(order) == 1:
        return f"（波浪线端连接{order[0]}）"
    return "（图中波浪线端自左至右依次连接" + "、".join(order) + "）"


# Preserve established callers of the original private names.
_linked_figure_order = linked_figure_order
_direction_note = direction_note
