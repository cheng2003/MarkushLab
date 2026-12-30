"""Create editable drawings and orchestrate their verified embedding in Word."""

import io
from math import isclose
from hashlib import sha256
import os
import re
import shutil
import threading
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

from docx.enum.text import WD_ALIGN_PARAGRAPH
from lxml import etree as LET
from rdkit import Chem
from rdkit.Chem import rdDepictor

from markush.chemistry import (FRAGMENT_CUT_FRACTION, atom_variable_positions, linked_scaffold_notes,
                        prepare_formula_layout, prepare_substituent_depiction, site_display_name)
from .cdx_audit import DrawingIntegrityError, read_fragment
from .figures import checked_png, fragment_bond_points, fragment_inches, render_structure_png

# The legacy markush.chemdraw module exposes the same binary tags and entry points.
from .cdx_codec import (
    CDX_HEADER as CDX_HEADER,
    CDX_END_OBJECT as CDX_END_OBJECT,
    CDX_OBJ_DOCUMENT as CDX_OBJ_DOCUMENT,
    CDX_OBJ_PAGE as CDX_OBJ_PAGE,
    CDX_OBJ_FRAGMENT as CDX_OBJ_FRAGMENT,
    CDX_OBJ_NODE as CDX_OBJ_NODE,
    CDX_OBJ_BOND as CDX_OBJ_BOND,
    CDX_OBJ_TEXT as CDX_OBJ_TEXT,
    CDX_OBJ_CURVE as CDX_OBJ_CURVE,
    CDX_PROP_FONT_TABLE as CDX_PROP_FONT_TABLE,
    CDX_PROP_2D_POSITION as CDX_PROP_2D_POSITION,
    CDX_PROP_BOUNDING_BOX as CDX_PROP_BOUNDING_BOX,
    CDX_PROP_COLOR_TABLE as CDX_PROP_COLOR_TABLE,
    CDX_PROP_NODE_TYPE as CDX_PROP_NODE_TYPE,
    CDX_PROP_NODE_ELEMENT as CDX_PROP_NODE_ELEMENT,
    CDX_PROP_ATOM_ISOTOPE as CDX_PROP_ATOM_ISOTOPE,
    CDX_PROP_ATOM_CHARGE as CDX_PROP_ATOM_CHARGE,
    CDX_PROP_ATOM_RADICAL as CDX_PROP_ATOM_RADICAL,
    CDX_PROP_ATOM_NUM_HYDROGENS as CDX_PROP_ATOM_NUM_HYDROGENS,
    CDX_PROP_ATOM_GENERIC_NICKNAME as CDX_PROP_ATOM_GENERIC_NICKNAME,
    CDX_PROP_ATOM_ENHANCED_STEREO_TYPE as CDX_PROP_ATOM_ENHANCED_STEREO_TYPE,
    CDX_PROP_ATOM_ENHANCED_STEREO_GROUP as CDX_PROP_ATOM_ENHANCED_STEREO_GROUP,
    CDX_PROP_BOND_ORDER as CDX_PROP_BOND_ORDER,
    CDX_PROP_BOND_DISPLAY as CDX_PROP_BOND_DISPLAY,
    CDX_PROP_BOND_BEGIN as CDX_PROP_BOND_BEGIN,
    CDX_PROP_BOND_END as CDX_PROP_BOND_END,
    CDX_PROP_BOND_CROSSING_BONDS as CDX_PROP_BOND_CROSSING_BONDS,
    CDX_PROP_TEXT as CDX_PROP_TEXT,
    CDX_PROP_BOND_LENGTH as CDX_PROP_BOND_LENGTH,
    CDX_PROP_CURVE_POINTS as CDX_PROP_CURVE_POINTS,
    CDX_NODE_TYPES as CDX_NODE_TYPES,
    CDX_ENHANCED_STEREO_TYPES as CDX_ENHANCED_STEREO_TYPES,
    CDX_RADICAL_MAP as CDX_RADICAL_MAP,
    CDX_BOND_ORDER_MAP as CDX_BOND_ORDER_MAP,
    CDX_BOND_DISPLAY_MAP as CDX_BOND_DISPLAY_MAP,
    cdxml_to_cdx,
    verify_drawing as _verify_drawing,
)
from .chemdraw_ole import (
    CHEMDRAW_OLE_CLSID as CHEMDRAW_OLE_CLSID,
    CHEMDRAW_OLE_PROGID as CHEMDRAW_OLE_PROGID,
    CHEMDRAW_USER_TYPE as CHEMDRAW_USER_TYPE,
    pack_chemdraw_ole,
    read_cdx_stream,
)
from .word_objects import (
    CT_NS,
    IMAGE_REL_TYPE,
    OLE_CONTENT_TYPE,
    OLE_REL_TYPE,
    O_NS as O_NS,
    REL_NS,
    R_NS as R_NS,
    V_NS as V_NS,
    W_NS as W_NS,
    EmbeddingAudit as _EmbeddingAudit,
    build_ole_run as _build_ole_run,
    replace_marker_run as _replace_marker_run,
    verify_embedded_word,
)

CHEMDRAW_PROGRAM_IDS = (
    ("ChemDraw_x64.Application", "ChemDraw_x64.Document.6.0"),
    ("ChemDraw.Application", "ChemDraw.Document.6.0"),
)


def _draw_external_bonds(page, nodes, source, cuts):
    """Change only the rendered boundary, after RDKit has assigned stereo and H."""
    by_pair = {frozenset((b.get("B"), b.get("E"))): b for b in page.iter("b")}
    for _, end, start in cuts:
        atom = source.GetAtomWithIdx(start)
        bond = source.GetBondBetweenAtoms(start, end)
        # A direct bond between two ports has no intervening group to project.
        if not atom.GetAtomicNum() or bond.GetBondType() == Chem.BondType.SINGLE:
            continue
        pair = frozenset((nodes[start].get("id"), nodes[end].get("id")))
        if pair not in by_pair:
            raise DrawingIntegrityError("ChemDraw 片段缺少外部连接键。")
        by_pair[pair].set("Order", "1")
        # NumHydrogens=0 is intentional. Omitting it lets editors infer a
        # new hydrogen on e.g. a doubly bound nitrogen after projection.
        nodes[start].set("NumHydrogens", str(atom.GetTotalNumHs()))


def cdxml(mol, *, x_sites=0, substituent=False, legend="", anonymous_cuts=False, inline_frame=None):
    """Export an editable drawing with the same variable and connection marks as the draft."""
    depiction = Chem.Mol(mol)
    if substituent:
        layout, cuts = prepare_substituent_depiction(mol)
        depiction.RemoveAllConformers()
        depiction.AddConformer(layout.GetConformer(), assignId=True)
    else:
        cuts = ()
        prepare_formula_layout(depiction, x_sites)
        if not depiction.GetNumConformers():
            rdDepictor.Compute2DCoords(depiction)
    document = ET.fromstring(Chem.MolToCDXMLBlock(depiction))
    page = document.find("page")
    nodes = page.findall(".//n")
    if len(nodes) != depiction.GetNumAtoms():
        raise ValueError("结构无法转换成 ChemDraw 图。")
    atom_nodes = dict(zip(range(len(nodes)), nodes, strict=True))
    # Named CDXML is the editor's re-importable source download. Only Word
    # uses anonymous cut points for the visual representation.
    if substituent and anonymous_cuts:
        _draw_external_bonds(page, atom_nodes, mol, cuts)
    units = None
    if inline_frame:
        # Use the actual cropped preview positions for the editable drawing.
        # Both renderers preserve the input atom order and y-down orientation.
        pixels, width, height, units = inline_frame
        for node, (x, y) in zip(nodes, pixels, strict=True):
            if not (0 <= x <= width and 0 <= y <= height):
                raise ValueError("取代基连接点超出预览边界，请核对结构。")
            node.set("p", f"{x*units:.2f} {y*units:.2f}")
        document.set("BondLength", f"{fragment_bond_points(units):.3f}")
    coords = {node.get("id"): tuple(map(float, node.get("p").split())) for node in nodes}
    next_id = max(int(element.get("id")) for element in document.iter() if element.get("id")) + 1
    new_points = []
    cut_curves = []

    def point(parent, tag, x, y):
        nonlocal next_id
        element = ET.SubElement(parent, tag, id=str(next_id), p=f"{x:.2f} {y:.2f}")
        new_points.append(element)
        next_id += 1
        return element

    def label(text, x, y, *, parent=page):
        ET.SubElement(point(parent, "t", x, y), "s", font="3", size="10").text = text

    cut_indices = {index for _, index, _ in cuts}
    variables = {}
    for site, atom in atom_variable_positions(depiction, x_sites, drawing=True).items():
        if (atom.GetFormalCharge() or atom.GetIsotope() or atom.GetNumRadicalElectrons()
                or atom.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED):
            raise ValueError(f"无法将 X{site} 的特殊原子属性安全地转换成 ChemDraw 变量。")
        variables[atom.GetIdx()] = f"X{site}"
    for atom in depiction.GetAtoms():
        index = atom.GetIdx()
        if atom.GetAtomicNum() and index not in variables:
            continue
        dummy = atom_nodes[index]
        x, y = coords[dummy.get("id")]
        display = variables.get(index) or (site_display_name(atom) if atom.GetAtomMapNum() else "*")
        # X is an atom in the formula, not a page caption over a fixed element.
        # Preserve the bond references and position, never the seed's hydrogen count.
        identity, position = dummy.get("id"), dummy.get("p")
        dummy.clear()
        dummy.attrib.update(id=identity, p=position, Element="0")
        if anonymous_cuts and index in cut_indices:
            # Keep an actual non-carbon attachment with no nickname or text run.
            dummy.set("NodeType", "ExternalConnectionPoint")
        else:
            dummy.attrib.update(NodeType="GenericNickname", GenericNickname=display)
            label(display, x, y, parent=dummy)
        if index not in cut_indices:
            continue
        neighbor_id = atom_nodes[atom.GetNeighbors()[0].GetIdx()].get("id")
        nx, ny = coords[neighbor_id]
        mark = ET.SubElement(page, "curve", id=str(next_id))
        next_id += 1
        cut_curves.append((mark, _cut_curve_points(nx, ny, x - nx, y - ny, units)))
    if not substituent:
        for index, text in linked_scaffold_notes(depiction).items():
            x, y = coords[atom_nodes[index].get("id")]
            label(text, x - 5, y + 13)

    if inline_frame:
        for curve, coordinates in cut_curves:
            curve.set("CurvePoints", " ".join(f"{x:.2f} {y:.2f}" for x, y in coordinates))
        bounds = f"0 0 {width*units:.2f} {height*units:.2f}"
        page.set("BoundingBox", bounds)
        document.set("BoundingBox", bounds)
        return ET.tostring(document, encoding="utf-8", xml_declaration=True)

    # RDKit may center structures at negative coordinates or use a sentinel for
    # a single atom. Move the complete drawing onto an ordinary positive page.
    curve_points = [position for _, positions in cut_curves for position in positions]
    legend_lines = legend.splitlines()
    if legend_lines:
        drawing_points = [tuple(map(float, node.get("p").split())) for node in nodes + new_points] + curve_points
        left = min(x for x, _ in drawing_points)
        bottom = max(y for _, y in drawing_points)
        for index, line in enumerate(legend_lines):
            label(line, left, bottom + 19 + index * 13)
    points = nodes + new_points
    positions = [(0., 0.) if len(nodes) == 1 and not new_points else tuple(map(float, node.get("p").split()))
                 for node in points]
    left, top = (min(values) for values in zip(*(positions + curve_points)))
    right, bottom = (max(values) for values in zip(*(positions + curve_points)))
    right = max(right, left + max(map(len, legend_lines), default=0) * 5)
    for node, (x, y) in zip(points, positions, strict=True):
        node.set("p", f"{x - left + 24:.2f} {y - top + 24:.2f}")
    for curve, coordinates in cut_curves:
        curve.set("CurvePoints", " ".join(f"{x - left + 24:.2f} {y - top + 24:.2f}" for x, y in coordinates))
    bounds = f"0 0 {right - left + 48:.2f} {bottom - top + 48:.2f}"
    page.set("BoundingBox", bounds)
    document.set("BoundingBox", bounds)
    return ET.tostring(document, encoding="utf-8", xml_declaration=True)


def _check_stereo(mol, x_sites, root):
    # Reference the original RDKit depiction, before the variable substitutions
    # and CDXML transforms. Bond direction alone does not detect reflected XY.
    source = Chem.Mol(mol)
    prepare_formula_layout(source, x_sites)
    if not source.GetNumConformers():
        rdDepictor.Compute2DCoords(source)
    original = ET.fromstring(Chem.MolToCDXMLBlock(source))

    def marks(tree):
        nodes = tree.findall(".//n")
        indexes = {node.get("id"): index for index, node in enumerate(nodes)}
        wedges = [(indexes[b.get("B")], indexes[b.get("E")], b.get("Display"))
                  for b in tree.iter("b") if b.get("Display")]
        groups = [(i, n.get("EnhancedStereoType"), n.get("EnhancedStereoGroupNum"))
                  for i, n in enumerate(nodes) if n.get("EnhancedStereoType")]
        return wedges, groups

    expected = marks(original)
    if marks(root) != expected:
        raise ValueError("ChemDraw 图的楔键或立体分组与原结构不一致。")
    if not expected[0] and not any(b.GetStereo() != Chem.BondStereo.STEREONONE for b in source.GetBonds()):
        return
    # The exporter only translates formula nodes and rounds to 0.01 pt.
    def relative(tree):
        points = [tuple(map(float, n.attrib["p"].split())) for n in tree.iter("n")]
        x0, y0 = points[0]
        return [(x - x0, y - y0) for x, y in points]
    for pair, ref in zip(relative(root), relative(original), strict=True):
        if not all(isclose(a, b, abs_tol=0.011) for a, b in zip(pair, ref)):
            raise ValueError("ChemDraw 立体结构的二维位置与原图不一致。")


def _check_cuts(mol, data, units):
    root = ET.fromstring(data)
    nodes = root.findall(".//n")
    _, cuts = prepare_substituent_depiction(mol)
    ends = {index for _, index, _ in cuts}
    curves = root.findall("./page/curve")
    if len(curves) != len(ends) or len(root.findall(".//curve")) != len(curves):
        raise ValueError("ChemDraw 切口曲线数量不一致。")
    for index, curve in zip(sorted(ends), curves, strict=True):
        neighbor, = mol.GetAtomWithIdx(index).GetNeighbors()
        x, y = map(float, nodes[index].attrib["p"].split())
        nx, ny = map(float, nodes[neighbor.GetIdx()].attrib["p"].split())
        # Read the visible curve itself, independently of the anonymous atom.
        # Its middle anchor must bisect the wave at the source bond's cut.
        cx = nx + FRAGMENT_CUT_FRACTION * (x - nx)
        cy = ny + FRAGMENT_CUT_FRACTION * (y - ny)
        points = list(map(float, curve.attrib["CurvePoints"].split()))
        if len(points) != 30 or not (isclose(points[14], cx, abs_tol=0.011)
                                     and isclose(points[15], cy, abs_tol=0.011)):
            raise ValueError("ChemDraw 切口曲线未落在对应连接键上。")
        expected = _cut_curve_points(nx, ny, x - nx, y - ny, units)
        if not all(isclose(value, ref, abs_tol=0.025)
                   for value, ref in zip(points, (v for pair in expected for v in pair), strict=True)):
            raise ValueError("ChemDraw 切口曲线形状或方向不一致。")


def _check_variable_nodes(mol, x_sites, data):
    """Check the editable variable and all its neighbours against the source graph."""
    root = ET.fromstring(data)
    nodes = root.findall(".//n")
    ids = [node.get("id") for node in nodes]
    if len(nodes) != mol.GetNumAtoms() or not all(ids) or len(set(ids)) != len(ids):
        raise ValueError("ChemDraw 图的原子数或编号与通式不一致。")
    _check_stereo(mol, x_sites, root)
    neighbours = {key: [] for key in ids}
    indexed = {key: i for i, key in enumerate(ids)}
    for bond in root.iter("b"):
        begin, end = bond.get("B"), bond.get("E")
        if begin not in neighbours or end not in neighbours:
            raise ValueError("ChemDraw 图含有无法核实的连接位置。")
        source = mol.GetBondBetweenAtoms(indexed[begin], indexed[end])
        if not source:
            raise ValueError("ChemDraw 图的连接与通式不一致。")
        order = bond.get("Order", "1")
        if (order not in ("1", "2", "1.5") if source.GetIsAromatic()
                else order != str(int(source.GetBondTypeAsDouble()))):
            raise ValueError("ChemDraw 图的键级与通式不一致。")
        neighbours[begin].append(end)
        neighbours[end].append(begin)
    variables = {atom.GetIdx(): f"X{site}" for site, atom in
                 atom_variable_positions(mol, x_sites, drawing=True).items()}
    for atom in mol.GetAtoms():
        node = nodes[atom.GetIdx()]
        expected = [ids[a.GetIdx()] for a in atom.GetNeighbors()]
        if sorted(neighbours[node.get("id")]) != sorted(expected):
            raise ValueError("ChemDraw 图的连接位置与通式不一致。")
        name = variables.get(atom.GetIdx())
        if not name and atom.GetAtomicNum():
            if (int(node.get("Element", "6")) != atom.GetAtomicNum()
                    or int(node.get("Charge", "0")) != atom.GetFormalCharge()
                    or int(node.get("Isotope", "0")) != atom.GetIsotope()):
                raise ValueError("ChemDraw 图的元素、电荷或同位素与通式不一致。")
            continue
        if not name:
            name = site_display_name(atom) if atom.GetAtomMapNum() else "*"
        if (node.get("NodeType") != "GenericNickname" or node.get("Element") != "0"
                or node.get("GenericNickname") != name or list(node.itertext()) != [name]
                or any(node.get(attr) for attr in ("Isotope", "Charge", "Radical", "NumHydrogens"))):
            raise ValueError(f"ChemDraw 图的 {name} 标号或连接位置与通式不一致。")


def _cut_curve_points(nx, ny, dx, dy, units=None):
    """Build the cut as an open Bézier graphic, without adding atoms or bonds."""
    cx, cy = nx + FRAGMENT_CUT_FRACTION * dx, ny + FRAGMENT_CUT_FRACTION * dy
    if units:
        # Match the 14-pixel half width of draw_substituent independently
        # of the stereo marks on the connecting bond.
        length = (dx*dx + dy*dy)**0.5
        if not length:
            raise ValueError("无法绘制长度为零的连接键。")
        scale = min(1., 14 * units / (0.4 * length))
        dx, dy = dx*scale, dy*scale
    points = []
    for index in range(5):
        anchor = -0.4 + 0.2 * index
        amplitude = 0.055 if index % 2 == 0 else -0.055
        # ChemDraw groups the incoming control, anchor, and outgoing control.
        for along, across in ((anchor - 0.06, -amplitude), (anchor, 0), (anchor + 0.06, amplitude)):
            points.append((cx + along * dy + across * dx, cy - along * dx + across * dy))
    return points


def registered_chemdraw():
    if os.name != "nt" or not shutil.which("powershell.exe"):
        return None
    import winreg

    def registered(name):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, name + r"\CLSID", 0, winreg.KEY_READ | view) as key:
                    if winreg.QueryValueEx(key, "")[0]:
                        return True
            except OSError:
                continue
        return False

    if registered("Word.Application"):
        return next((pair for pair in CHEMDRAW_PROGRAM_IDS if all(registered(name) for name in pair)), None)
    return None


def word_available():
    return True


_EMBED_LOCK = threading.Lock()


class EditableFigures:
    def __init__(self):
        self.files = []
        self._previews = {}
        self._sources = {}
        self._checked_xml = {}
        self._sealed = None

    def draw(self, doc, mol, width, height, inches, *, monochrome=False, x_sites=0, substituent=False,
             paragraph=None, legend="", description=""):
        inline_fragment = substituent and paragraph is not None
        atom_pixels = [] if inline_fragment and not legend else None
        preview_png, px_w, px_h = checked_png(
            render_structure_png, mol, width, height, monochrome=monochrome, x_sites=x_sites, substituent=substituent,
            inline_fragment=inline_fragment, legend=legend, atom_pixels=atom_pixels,
        )
        if inline_fragment:
            inches = fragment_inches(px_w, paragraph, px_h)
        data = cdxml(Chem.Mol(mol), x_sites=x_sites, substituent=substituent, legend=legend,
                     anonymous_cuts=substituent,
                     inline_frame=(atom_pixels, px_w, px_h, inches*72/px_w) if atom_pixels else None)
        try:
            if substituent:
                _check_cuts(mol, data, inches * 72 / px_w if atom_pixels else None)
            else:
                _check_variable_nodes(mol, x_sites, data)
        except (ValueError, ET.ParseError, RuntimeError, KeyError, IndexError, TypeError) as exc:
            raise DrawingIntegrityError(str(exc)) from exc
        width_pt = inches * 72.0
        height_pt = width_pt * (px_h / px_w) if px_w else inches * 72.0 * height / width
        marker = f"{self.marker_prefix}{len(self.files) + 1:04d}__"
        self._checked_xml[marker] = sha256(data).digest()
        self.files.append((marker, data, inches, height_pt / 72.0))
        self._previews[marker] = (preview_png, width_pt, height_pt, description)
        self._sources[marker] = (description, sha256(preview_png).digest(), Chem.Mol(mol) if substituent else None)
        if paragraph is None:
            paragraph = doc.add_paragraph()
            paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        paragraph.add_run(marker)
        return paragraph

    def checked_embed(self, template):
        self._sealed = None
        data = self.embed(template)
        if self._sealed != sha256(data).digest():
            raise DrawingIntegrityError("Word 核对后内容发生变化，已停止导出。")
        return data

    def embed(self, template):
        if not self.files:
            raise ValueError("当前草稿没有可嵌入的结构图。")
        with _EMBED_LOCK:
            try:
                return self._embed(template)
            except DrawingIntegrityError:
                raise
            except ValueError as exc:
                raise DrawingIntegrityError(str(exc)) from exc
            except Exception as exc:
                raise DrawingIntegrityError("无法生成或核对 Word 中的 ChemDraw 结构图。") from exc

    def _embed(self, template):
        try:
            with ZipFile(io.BytesIO(template), "r") as source:
                entries = {name: source.read(name) for name in source.namelist()}
        except BadZipFile as exc:
            raise ValueError("无法读取 Word 模板。") from exc

        doc_root = LET.fromstring(entries["word/document.xml"])
        rels_root = LET.fromstring(entries["word/_rels/document.xml.rels"])
        ct_root = LET.fromstring(entries["[Content_Types].xml"])
        audit = _EmbeddingAudit(doc_root, self._sources)

        existing_exts = {
            el.get("Extension", "").casefold()
            for el in ct_root.findall(f"{{{CT_NS}}}Default")
        }
        if "bin" not in existing_exts:
            LET.SubElement(ct_root, f"{{{CT_NS}}}Default", {"Extension": "bin", "ContentType": OLE_CONTENT_TYPE})
        if "png" not in existing_exts:
            LET.SubElement(ct_root, f"{{{CT_NS}}}Default", {"Extension": "png", "ContentType": "image/png"})

        max_rid = 0
        for rel in rels_root.findall(f"{{{REL_NS}}}Relationship"):
            match = re.fullmatch(r"rId(\d+)", rel.get("Id", ""))
            if match:
                max_rid = max(max_rid, int(match.group(1)))

        def next_rid():
            nonlocal max_rid
            max_rid += 1
            return f"rId{max_rid}"

        def unique_path(prefix, suffix):
            idx = 1
            while f"word/{prefix}{idx}{suffix}" in entries:
                idx += 1
            return f"{prefix}{idx}{suffix}"

        for index, (marker, data, _, _) in enumerate(self.files, 1):
            preview_info = self._previews.get(marker)
            if preview_info is None:
                raise ValueError("Word 模板缺少结构图预览。")
            preview_png, width_pt, height_pt, description = preview_info
            if sha256(data).digest() != self._checked_xml[marker]:
                raise DrawingIntegrityError("ChemDraw 图与核对过的原件不一致。")
            cdx_bytes = cdxml_to_cdx(data)
            _verify_drawing(cdx_bytes, data)
            ole_bytes = pack_chemdraw_ole(cdx_bytes)
            if read_cdx_stream(ole_bytes) != cdx_bytes:
                raise ValueError("ChemDraw 对象未保留对应的结构图数据。")

            img_target = unique_path("media/chemdrawPreview", ".png")
            ole_target = unique_path("embeddings/oleObject", ".bin")
            entries["word/" + img_target] = preview_png
            entries["word/" + ole_target] = ole_bytes

            img_rid = next_rid()
            ole_rid = next_rid()
            shape_id, object_id = f"_x0000_i{1024 + index}", f"_{1000000000 + index}"
            audit.figures[ole_rid] = (marker, shape_id, object_id, img_rid, description)
            audit.parts[img_rid] = (IMAGE_REL_TYPE, img_target, preview_png)
            audit.parts[ole_rid] = (OLE_REL_TYPE, ole_target, ole_bytes)
            LET.SubElement(rels_root, f"{{{REL_NS}}}Relationship", {
                "Id": img_rid, "Type": IMAGE_REL_TYPE, "Target": img_target,
            })
            LET.SubElement(rels_root, f"{{{REL_NS}}}Relationship", {
                "Id": ole_rid, "Type": OLE_REL_TYPE, "Target": ole_target,
            })

            run = _build_ole_run(
                shape_id,
                object_id,
                img_rid,
                ole_rid,
                width_pt,
                height_pt,
                description=description,
                include_shapetype=(index == 1),
            )
            if not _replace_marker_run(doc_root, marker, run):
                raise ValueError("Word 模板缺少结构图占位标记。")

        entries["word/document.xml"] = LET.tostring(doc_root, xml_declaration=True, encoding="UTF-8", standalone=True)
        entries["word/_rels/document.xml.rels"] = LET.tostring(rels_root, xml_declaration=True, encoding="UTF-8", standalone=True)
        entries["[Content_Types].xml"] = LET.tostring(ct_root, xml_declaration=True, encoding="UTF-8", standalone=True)

        out = io.BytesIO()
        with ZipFile(out, "w", compression=ZIP_DEFLATED) as target:
            for name, content in entries.items():
                target.writestr(name, content)
        result = out.getvalue()
        verify_word(result, len(self.files), _audit=audit)
        self._sealed = sha256(result).digest()
        return result

    marker_prefix = "__MARKUSH_EDITABLE_FIGURE_"


def verify_word(data, figure_count, *, _audit=None):
    return verify_embedded_word(
        data,
        figure_count,
        marker_prefix=EditableFigures.marker_prefix,
        program_ids=CHEMDRAW_PROGRAM_IDS,
        read_cdx_stream=read_cdx_stream,
        read_fragment=read_fragment,
        audit=_audit,
    )
