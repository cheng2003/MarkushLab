"""Prepare chemical figures, atom coordinates and editable drawings."""
import re
from base64 import b64encode
from functools import lru_cache
from itertools import combinations
from math import atan2, cos, hypot, isfinite, pi, sin
from rdkit import Chem
from rdkit.Chem import rdCoordGen, rdDepictor
from rdkit.Chem.Draw import rdMolDraw2D
from rdkit.Geometry import Point2D
from .inputs import molecule
from .sites import (
    atom_variable_positions, RING_LABEL, CUSTOM_SITE_AAM_OFFSET, V3000_ATOM_LINE,
    custom_variable_label, site_display_name, draft_smiles_molecule,
)
from .links import linked_scaffold_notes


def prepare_formula_layout(mol, x_sites):
    if x_sites > 2:
        rdDepictor.Compute2DCoords(mol, nFlipsPerSample=3, nSample=100, sampleSeed=42)
    if mol.GetRingInfo().NumRings() < 2:
        return
    if not mol.GetNumConformers():
        rdDepictor.Compute2DCoords(mol)
    original = mol.GetConformer()
    bonds = [(bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()) for bond in mol.GetBonds()]
    separate = [(a, b, c, d) for (a, b), (c, d) in combinations(bonds, 2) if len({a, b, c, d}) == 4]

    def crossings(conformer):
        positions = [conformer.GetAtomPosition(i) for i in range(mol.GetNumAtoms())]

        def side(a, b, c):
            return (b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x)

        return sum(
            side(positions[a], positions[b], positions[c]) * side(positions[a], positions[b], positions[d]) < -1e-6
            and side(positions[c], positions[d], positions[a]) * side(positions[c], positions[d], positions[b]) < -1e-6
            for a, b, c, d in separate
        )

    score = crossings(original)
    if not score:
        return
    alternative = Chem.Mol(mol)
    parameters = rdCoordGen.CoordGenParams()
    rdCoordGen.AddCoords(alternative, parameters)
    if crossings(alternative.GetConformer()) < score:
        mol.RemoveAllConformers()
        mol.AddConformer(alternative.GetConformer(), assignId=True)


def draft_figure_molfile_with_labels(mol, x_sites, *, substituent=False):
    mol = Chem.Mol(mol)
    if substituent:
        depiction, _ = prepare_substituent_depiction(mol)
        mol.RemoveAllConformers()
        mol.AddConformer(depiction.GetConformer(), assignId=True)
    else:
        prepare_formula_layout(mol, x_sites)
    custom_labels = {}
    for atom in mol.GetAtoms():
        if atom.GetAtomicNum() != 0:
            continue
        number = atom.GetAtomMapNum()
        label = custom_variable_label(atom)
        if number > 0 and ((label and label != f"R{number}") or number > 32):
            encoded = CUSTOM_SITE_AAM_OFFSET + number
            atom.SetAtomMapNum(encoded)
            atom.SetIsotope(0)
            atom.ClearProp("atomLabel")
            custom_labels[str(encoded)] = label or f"R{number}"
        elif 1 <= number <= 32 and not atom.GetIsotope():
            Chem.SetAtomRLabel(atom, number)
            atom.SetAtomMapNum(0)
    if not mol.GetStereoGroups() and any(atom.GetChiralTag() in (
            Chem.ChiralType.CHI_TETRAHEDRAL_CW, Chem.ChiralType.CHI_TETRAHEDRAL_CCW) for atom in mol.GetAtoms()):
        # A SMILES-specified stereocenter is absolute unless enhanced stereo says otherwise.
        mol.SetIntProp("_MolFileChiralFlag", 1)
    block = Chem.MolToMolBlock(mol, forceV3000=True)
    if custom_labels:
        # RDKit serializes mapped dummy atoms as unquoted "R" in V3000; normalize to "*" for Ketcher.
        out = []
        in_atoms = False
        for line in block.splitlines():
            stripped = line.strip()
            if stripped == "M  V30 BEGIN ATOM":
                in_atoms = True
            elif stripped == "M  V30 END ATOM":
                in_atoms = False
            elif in_atoms and (match := V3000_ATOM_LINE.match(line)) and match[3] == "R":
                line = f"{match[1]}{match[2]} *{match[4]}"
            out.append(line)
        block = "\n".join(out) + ("\n" if block.endswith("\n") else "")
    return block, custom_labels


def draft_figure_molfile(mol, x_sites, *, substituent=False):
    molfile, _ = draft_figure_molfile_with_labels(mol, x_sites, substituent=substituent)
    return molfile


def format_svg_variable_label(label, *, compact=False):
    if re.fullmatch(RING_LABEL, label):
        # RDKit lays out bytes, not Chinese glyphs. Reserve a single two-letter
        # atom label so bond ends, highlights and the viewport still fit.
        return "Ww"
    if compact and (match := re.fullmatch(r"([A-Za-z]+)(\d+)([a-zA-Z]*)", label)):
        return f"{match[1]}<sub>{match[2]}{match[3]}</sub>"
    return label


def draw_variable_labels(mol, options, *, x1=False, x_sites=0):
    prepare_formula_layout(mol, x_sites)
    for index, number in linked_scaffold_notes(mol).items():
        mol.GetAtomWithIdx(index).SetProp("atomNote", number)
    if x_sites > 2:
        options.maxFontSize = min(options.maxFontSize, 18)
    for atom in mol.GetAtoms():
        if atom.GetAtomicNum() == 0 and atom.GetAtomMapNum():
            label = site_display_name(atom)
            options.atomLabels[atom.GetIdx()] = format_svg_variable_label(label, compact=x_sites > 2)
    for number, atom in atom_variable_positions(mol, x_sites or int(x1), drawing=True).items():
        options.atomLabels[atom.GetIdx()] = f"X<sub>{number}</sub>" if x_sites > 2 else f"X{number}"


FRAGMENT_CUT_FRACTION = 0.76


def substituent_variable_label(atom):
    if atom.GetAtomicNum() == 0 and atom.HasProp("atomLabel"):
        label = custom_variable_label(atom)
        if label and not re.fullmatch(r"R[1-9]\d*", label):
            return label
    return ""


def _balance_bridged_layout(mol):
    """Try a second 2D layout for highly distorted polycycles. Only move coordinates."""
    n = mol.GetNumAtoms()
    if (mol.GetNumBonds() <= n or n > 200 or len(Chem.GetMolFrags(mol)) != 1
            or any(a.GetChiralTag() for a in mol.GetAtoms())
            or any(b.GetStereo() or b.GetBondDir() for b in mol.GetBonds())):
        return

    bonds = [(b.GetBeginAtomIdx(), b.GetEndAtomIdx()) for b in mol.GetBonds()]

    def measure(conf):
        points = [conf.GetAtomPosition(i) for i in range(n)]
        lengths = [points[i].Distance(points[j]) for i, j in bonds]
        mean = sum(lengths) / len(lengths)
        if not isfinite(mean) or mean < 1e-6:
            return None
        return points, mean, max(abs(d / mean - 1) for d in lengths)

    original = measure(mol.GetConformer())
    if not original or original[2] < 0.25:
        return
    alternative = Chem.Mol(mol)
    alternative.RemoveAllConformers()
    try:
        rdCoordGen.AddCoords(alternative)
        layout = measure(alternative.GetConformer())
    except (RuntimeError, ValueError):
        return
    if not layout or layout[2] >= min(original[2], 0.22):
        return
    points, mean, _ = layout
    if any(a.Distance(b) < 0.35 * mean for a, b in combinations(points, 2)):
        return
    conf = mol.GetConformer()
    for i, point in enumerate(points):
        conf.SetAtomPosition(i, point * (1.5 / mean))


def prepare_substituent_depiction(mol):
    depiction = Chem.Mol(mol)
    attachments = sorted((atom.GetAtomMapNum(), atom.GetIdx(), atom.GetNeighbors()[0].GetIdx())
                         for atom in depiction.GetAtoms() if atom.GetAtomicNum() == 0
                         and atom.GetAtomMapNum() > 0 and atom.GetDegree() == 1
                         and not substituent_variable_label(atom)
                         and (atom.GetNeighbors()[0].GetAtomicNum() != 0 or atom.GetNeighbors()[0].GetDegree() == 1))
    for atom in depiction.GetAtoms():
        atom.SetAtomMapNum(0)
    for _, index, _ in attachments:
        depiction.GetAtomWithIdx(index).SetIsotope(0)
    rdDepictor.Compute2DCoords(depiction)
    _balance_bridged_layout(depiction)
    if len(attachments) > 1:
        conformer = depiction.GetConformer()
        cuts = []
        for _, end, neighbor in attachments:
            start = conformer.GetAtomPosition(neighbor)
            delta = conformer.GetAtomPosition(end) - start
            cuts.append(start + delta * FRAGMENT_CUT_FRACTION)

        def projection(point, angle):
            return point.x * cos(angle) - point.y * sin(angle)

        if len(cuts) == 2:
            direction = cuts[1] - cuts[0]
            if abs(direction.x) >= 0.65 * hypot(direction.x, direction.y):
                angle = 0 if direction.x >= 0 else pi
            else:
                angle = -atan2(direction.y, direction.x)
        else:
            # Give the cut marks distinct horizontal positions while preserving stereochemistry.
            def separation(angle):
                positions = sorted(projection(cut, angle) for cut in cuts)
                return min(right - left for left, right in zip(positions, positions[1:]))

            angle = max((step * pi / 36 for step in range(36)), key=separation)
        for index in range(depiction.GetNumAtoms()):
            point = conformer.GetAtomPosition(index)
            conformer.SetAtomPosition(index, (projection(point, angle), point.x * sin(angle) + point.y * cos(angle), 0))
        attachments = [site for _, site in sorted(zip((projection(cut, angle) for cut in cuts), attachments))]
    return depiction, attachments


@lru_cache(maxsize=2048)
def fragment_endpoint_order(smiles):
    """Match the left-to-right order of the visible cut marks."""
    mol = molecule(smiles)
    if mol is None:
        return ()
    _, attachments = prepare_substituent_depiction(mol)
    return tuple(site for site, _, _ in attachments)


def cut_bond_display(layout, attachments):
    """Project verified cut bonds on a drawing copy only. Never sanitize this copy."""
    shown = Chem.Mol(layout)
    for _, end, index in attachments:
        atom = shown.GetAtomWithIdx(index)
        bond = shown.GetBondBetweenAtoms(end, index)
        if not atom.GetAtomicNum() or bond.GetBondType() == Chem.BondType.SINGLE:
            continue
        atom.SetNumExplicitHs(layout.GetAtomWithIdx(index).GetTotalNumHs())
        atom.SetNoImplicit(True)
        bond.SetIsAromatic(False)
        bond.SetBondType(Chem.BondType.SINGLE)
    return shown


def draw_substituent(drawer, mol, *, highlight=None, port_prefix=None):
    """Use cut-bond marks for mapped attachment atoms in the fragment drawing."""
    depiction, attachments = prepare_substituent_depiction(mol)
    # Numbered cutting tools show the editable source and actual bond orders.
    if port_prefix is None:
        depiction = cut_bond_display(depiction, attachments)
    options = drawer.drawOptions()
    options.padding = 0.17
    cuts = {index for _, index, _ in attachments}
    if port_prefix is not None and len(attachments) == 1:
        # Face the external end towards the left. Rotate, never reflect a wedge.
        _, index, _ = attachments[0]
        conf = depiction.GetConformer()
        if conf.GetAtomPosition(index).x > 0:
            for i in range(depiction.GetNumAtoms()):
                p = conf.GetAtomPosition(i)
                conf.SetAtomPosition(i, (-p.x, -p.y, 0))
    for atom in mol.GetAtoms():
        if atom.GetAtomicNum() == 0 and (site := atom.GetAtomMapNum()):
            index = atom.GetIdx()
            label = substituent_variable_label(atom) or f"R{site}"
            if index in cuts:
                options.atomLabels[index] = f"*<sub>{port_prefix}{site}</sub>" if port_prefix is not None else ""
            else:
                options.atomLabels[index] = format_svg_variable_label(label)
    drawer.DrawMolecule(depiction, highlightAtoms=highlight or [])
    black = (0., 0., 0.)
    drawer.SetColour(black)
    # The cut mark is separate from the bond and its stereochemical wedge.
    for _, index, attached in attachments:
        end, start = drawer.GetDrawCoords(index), drawer.GetDrawCoords(attached)
        dx, dy = end.x - start.x, end.y - start.y
        length = (dx * dx + dy * dy) ** 0.5
        if not length:
            continue
        ux, uy = dx / length, dy / length
        fraction = 0.64 if port_prefix is not None else FRAGMENT_CUT_FRACTION
        if port_prefix is not None and attached in cuts:
            # A direct bond already has two labelled endpoints.
            continue
        cx, cy = start.x + fraction * dx, start.y + fraction * dy
        half_width = min(14.0, 0.40 * length)
        p1 = Point2D(cx + uy * half_width, cy - ux * half_width)
        p2 = Point2D(cx - uy * half_width, cy + ux * half_width)
        drawer.DrawWavyLine(p1, p2, black, black, 6, min(2.4, 0.09 * length), True)


def draw_cut_geometry(mol, mode="saved", x_sites=0):
    """Use one RDKit drawing pass for the picture, atom masks and clickable bonds."""
    width, height = 840, 340
    saved = mode == "saved"
    drawer = (rdMolDraw2D.MolDraw2DCairo if saved else rdMolDraw2D.MolDraw2DSVG)(width, height)
    options = drawer.drawOptions()
    options.padding = .13
    options.bondLineWidth = 3
    sites = {}
    if not saved:
        options.useBWAtomPalette()
        options.clearBackground = False
        options.maxFontSize = 54
    if mode in ("fragment", "segment"):
        # The canonical exterior is numbered independently of term ports.
        # Keep visibly different namespaces, e.g. *A1 vs *1 for internal bonds.
        draw_substituent(drawer, mol, port_prefix="A" if mode == "fragment" else "")
    else:
        if saved:
            for atom in mol.GetAtoms():
                if not atom.GetAtomicNum():
                    options.atomLabels[atom.GetIdx()] = "*"
        elif mode == "formula":
            draw_variable_labels(mol, options, x_sites=x_sites)
            sites = {f"R{a.GetAtomMapNum()}": a.GetIdx() for a in mol.GetAtoms()
                     if not a.GetAtomicNum() and a.GetAtomMapNum()}
            sites.update({f"X{n}": a.GetIdx() for n, a in atom_variable_positions(mol, x_sites, drawing=True).items()})
        drawer.DrawMolecule(mol)
    points = [(drawer.GetDrawCoords(i).x, drawer.GetDrawCoords(i).y) for i in range(mol.GetNumAtoms())]
    lines = [(b.GetBeginAtomIdx(), b.GetEndAtomIdx()) for b in mol.GetBonds()]
    if not points or any(not isfinite(v) for p in points for v in p):
        raise ValueError("无法定位结构图。")
    drawer.FinishDrawing()
    image = drawer.GetDrawingText()
    if not saved:
        if mode == "formula":
            image = svg_ring_labels(image, ring_labels(mol))
        image = image.encode()
    return dict(image=b64encode(image).decode(), points=points, lines=lines, sites=sites,
                orders=[str(b.GetBondType()) for b in mol.GetBonds()],
                ports={a.GetIdx(): a.GetAtomMapNum() for a in mol.GetAtoms() if not a.GetAtomicNum()})


def cut_map(smiles, mode="fragment", x_sites=0):
    graph = molecule(smiles)
    if not graph:
        raise ValueError("无法绘制结构。")
    geometry = draw_cut_geometry(graph, mode, x_sites)
    # Use the indices of the very same drawing. This is display metadata only.
    if mode == "fragment":
        geometry["elements"] = [a.GetSymbol() for a in graph.GetAtoms()]
    return geometry


def ring_labels(mol):
    return {atom.GetIdx(): name for atom in mol.GetAtoms()
            if (name := custom_variable_label(atom)) and re.fullmatch(RING_LABEL, name)}


def ring_label_boxes(drawing, names):
    """Follow RDKit's exact glyph positions, including west-facing and internal sites.

    The SVG and Cairo renderers use the same FreeType layout. Only paths owned
    by the target atom are labels. Bonds and highlighted circles stay in place.
    """
    for index, name in names.items():
        paths = re.findall(rf"<path class='atom-{index}' d='[^']+' fill='[^']+'\s*/>", drawing)
        if len(paths) != 2:
            raise ValueError(f"无法可靠定位 {name} 的图示，请核对通式。")
        positions = [(float(x),float(y)) for path in paths
                     for x,y in re.findall(r"[ML] (-?[\d.]+) (-?[\d.]+)", path)]
        xs, ys = zip(*positions)
        bounds = min(xs),min(ys),max(xs),max(ys)
        yield index, name, paths, bounds


def svg_ring_labels(drawing, names):
    for index, name, paths, (left,top,right,bottom) in ring_label_boxes(drawing,names):
        size = min((right-left)/1.85, (bottom-top)*1.15)
        text = (f"<text class='atom-{index}' x='{(left+right)/2:.2f}' y='{(top+bottom)/2:.2f}' "
                f"text-anchor='middle' dominant-baseline='central' font-size='{size:.2f}' "
                f"font-family='Microsoft YaHei, SimHei, sans-serif'>{name}</text>")
        drawing = drawing.replace(paths[0], text, 1).replace(paths[1], "", 1)
    return drawing


@lru_cache(maxsize=4096)
def svg_cached(smiles, highlight_key, width, height, monochrome, x1, x_sites, substituent, fragment=(), anchors=()):
    mol = molecule(smiles) or draft_smiles_molecule(smiles, auto_number=True)
    if not mol:
        raise ValueError("无法绘制结构。")
    drawer = rdMolDraw2D.MolDraw2DSVG(width, height)
    options = drawer.drawOptions()
    if monochrome:
        options.useBWAtomPalette()
    options.clearBackground = False
    options.padding = 0.09
    options.bondLineWidth = 1.75
    visible = [idx for idx in highlight_key if 0 <= idx < mol.GetNumAtoms()]
    if substituent:
        draw_substituent(drawer, mol, highlight=visible)
    else:
        draw_variable_labels(mol, options, x1=x1, x_sites=x_sites)
        if fragment or anchors:
            colors = {i: (.49, .87, .78) for i in fragment if 0 <= i < mol.GetNumAtoms()}
            colors.update({i: (1., .74, .32) for i in anchors if 0 <= i < mol.GetNumAtoms()})
            bonds = {b.GetIdx(): (.49, .87, .78) for b in mol.GetBonds()
                     if b.GetBeginAtomIdx() in fragment and b.GetEndAtomIdx() in fragment}
            drawer.DrawMolecule(mol, highlightAtoms=list(colors), highlightAtomColors=colors,
                                highlightBonds=list(bonds), highlightBondColors=bonds)
            visible = list(colors)
        else:
            drawer.DrawMolecule(mol, highlightAtoms=visible)
    drawer.FinishDrawing()
    drawing = svg_ring_labels(drawer.GetDrawingText(), ring_labels(mol))
    if monochrome and not visible:
        # RDKit can color individual annotations outside the atom palette.
        for color in set(re.findall(r"#[0-9a-fA-F]{6}\b", drawing)):
            if not color[1:3] == color[3:5] == color[5:7]:
                drawing = drawing.replace(color, "#000000")
    return drawing


def svg(smiles, highlight=None, width=340, height=205, *, monochrome=False, x1=False, x_sites=0,
        substituent=False, fragment=(), anchors=()):
    key = tuple(highlight) if highlight else ()
    return svg_cached(str(smiles), key, int(width), int(height), bool(monochrome), bool(x1), int(x_sites),
                       bool(substituent), tuple(fragment), tuple(anchors))


def svg_cache_info():
    info = svg_cached.cache_info()
    return {"hits": info.hits, "misses": info.misses, "size": info.currsize, "maxsize": info.maxsize}
