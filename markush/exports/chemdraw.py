import io
from hashlib import sha256
import os
import re
import shutil
import struct
import threading
from uuid import UUID
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

from docx.enum.text import WD_ALIGN_PARAGRAPH
from lxml import etree as LET
from rdkit import Chem
from rdkit.Chem import rdDepictor

from markush.chemistry import (FRAGMENT_CUT_FRACTION, atom_variable_positions, linked_scaffold_notes,
                        prepare_formula_layout, prepare_substituent_depiction, site_display_name)
from .cdx_audit import DrawingIntegrityError, read_fragment
from .figures import fragment_bond_points, fragment_inches, render_structure_png


CHEMDRAW_PROGRAM_IDS = (
    ("ChemDraw_x64.Application", "ChemDraw_x64.Document.6.0"),
    ("ChemDraw.Application", "ChemDraw.Document.6.0"),
)
CHEMDRAW_OLE_PROGID = "ChemDraw.Document.6.0"
CHEMDRAW_OLE_CLSID = UUID("41BA6D21-A02E-11CE-8FD9-0020AFD1F20C").bytes_le
CHEMDRAW_USER_TYPE = "CS ChemDraw Drawing"

CDX_HEADER = b"VjCD0100\x04\x03\x02\x01" + b"\x00" * 10
CDX_END_OBJECT = b"\x00\x00"

CDX_OBJ_DOCUMENT = 0x8000
CDX_OBJ_PAGE = 0x8001
CDX_OBJ_FRAGMENT = 0x8003
CDX_OBJ_NODE = 0x8004
CDX_OBJ_BOND = 0x8005
CDX_OBJ_TEXT = 0x8006
CDX_OBJ_CURVE = 0x8008

CDX_PROP_FONT_TABLE = 0x0100
CDX_PROP_2D_POSITION = 0x0200
CDX_PROP_BOUNDING_BOX = 0x0204
CDX_PROP_COLOR_TABLE = 0x0300
CDX_PROP_NODE_TYPE = 0x0400
CDX_PROP_NODE_ELEMENT = 0x0402
CDX_PROP_ATOM_ISOTOPE = 0x0420
CDX_PROP_ATOM_CHARGE = 0x0421
CDX_PROP_ATOM_RADICAL = 0x0422
CDX_PROP_ATOM_NUM_HYDROGENS = 0x042B
CDX_PROP_ATOM_GENERIC_NICKNAME = 0x0433
CDX_PROP_ATOM_ENHANCED_STEREO_TYPE = 0x0446
CDX_PROP_ATOM_ENHANCED_STEREO_GROUP = 0x0447
CDX_PROP_BOND_ORDER = 0x0600
CDX_PROP_BOND_DISPLAY = 0x0601
CDX_PROP_BOND_BEGIN = 0x0604
CDX_PROP_BOND_END = 0x0605
CDX_PROP_BOND_CROSSING_BONDS = 0x060E
CDX_PROP_TEXT = 0x0700
CDX_PROP_BOND_LENGTH = 0x0805
CDX_PROP_CURVE_POINTS = 0x0A23

CDX_NODE_TYPES = {"Unspecified": 0, "Element": 1, "GenericNickname": 7, "ExternalConnectionPoint": 12}
CDX_ENHANCED_STEREO_TYPES = {"Unspecified": 0, "None": 1, "Absolute": 2, "Or": 3, "And": 4}
CDX_RADICAL_MAP = {
    "None": 0,
    "Singlet": 1,
    "Doublet": 2,
    "Triplet": 3,
}
CDX_BOND_ORDER_MAP = {
    "1": 0x0001,
    "2": 0x0002,
    "3": 0x0004,
    "4": 0x0008,
    "5": 0x0010,
    "6": 0x0020,
    "0.5": 0x0040,
    "1.5": 0x0080,
    "2.5": 0x0100,
    "3.5": 0x0200,
    "4.5": 0x0400,
    "5.5": 0x0800,
    "dative": 0x1000,
    "ionic": 0x2000,
    "hydrogen": 0x4000,
    "threecenter": 0x8000,
}
CDX_BOND_DISPLAY_MAP = {
    "Solid": 0,
    "Dash": 1,
    "Hash": 2,
    "WedgedHashBegin": 3,
    "WedgedHashEnd": 4,
    "Bold": 5,
    "WedgeBegin": 6,
    "WedgeEnd": 7,
    "Wavy": 8,
    "HollowWedgeBegin": 9,
    "HollowWedgeEnd": 10,
    "WavyWedgeBegin": 11,
    "WavyWedgeEnd": 12,
    "Dot": 13,
    "DashDot": 14,
}

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
V_NS = "urn:schemas-microsoft-com:vml"
O_NS = "urn:schemas-microsoft-com:office:office"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
IMAGE_REL_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"
OLE_REL_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/oleObject"
OLE_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.oleObject"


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


def _check_variable_nodes(mol, x_sites, data):
    """Check the editable variable and all its neighbours against the source graph."""
    root = ET.fromstring(data)
    nodes = root.findall(".//n")
    ids = [node.get("id") for node in nodes]
    if len(nodes) != mol.GetNumAtoms() or not all(ids) or len(set(ids)) != len(ids):
        raise ValueError("ChemDraw 图的原子数或编号与通式不一致。")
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
        # Match the 14-pixel half width of draw_substituent without changing
        # the bond itself (which may be a wedge or a double bond).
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


def _cdx_coord(value):
    return int(round(float(value) * 65536))


def _cdx_prop(tag, payload):
    if len(payload) < 0xFFFF:
        return struct.pack("<HH", tag, len(payload)) + payload
    return struct.pack("<HHI", tag, 0xFFFF, len(payload)) + payload


def _cdx_obj(tag, obj_id, body):
    return struct.pack("<HI", tag, obj_id) + body + CDX_END_OBJECT


def _cdx_point2d(text):
    x, y = map(float, text.split())
    return struct.pack("<ii", _cdx_coord(y), _cdx_coord(x))


def _cdx_rect(text):
    left, top, right, bottom = map(float, text.split())
    return struct.pack("<iiii", _cdx_coord(top), _cdx_coord(left), _cdx_coord(bottom), _cdx_coord(right))


def _cdx_font_table():
    fonts = (
        (3, 65001, b"Arial"),
        (4, 65001, b"Times New Roman"),
    )
    parts = [struct.pack("<HH", 0x0001, len(fonts))]
    for font_id, charset, name in fonts:
        parts.append(struct.pack("<HHH", font_id, charset, len(name)) + name)
    return b"".join(parts)


def _cdx_color_table():
    return struct.pack("<H", 2) + struct.pack("<HHH", 65535, 65535, 65535) + struct.pack("<HHH", 0, 0, 0)


def _cdx_text_object(element):
    obj_id = int(element.get("id", "0"))
    parts = []
    if p := element.get("p"):
        parts.append(_cdx_prop(CDX_PROP_2D_POSITION, _cdx_point2d(p)))
    runs = []
    chunks = []
    offset = 0
    styled = list(element.findall("s"))
    if styled:
        for span in styled:
            raw = (span.text or "").encode("utf-8")
            font_id = int(span.get("font", "3"))
            face = int(span.get("face", "0"))
            size = int(round(float(span.get("size", "10")) * 20))
            color = int(span.get("color", "3"))
            runs.append(struct.pack("<HHHHH", offset, font_id, face, size, color))
            chunks.append(raw)
            offset += len(raw)
    else:
        raw = "".join(element.itertext()).encode("utf-8")
        runs.append(struct.pack("<HHHHH", 0, 3, 0, 200, 3))
        chunks.append(raw)
    payload = struct.pack("<H", len(runs)) + b"".join(runs) + b"".join(chunks)
    parts.append(_cdx_prop(CDX_PROP_TEXT, payload))
    return _cdx_obj(CDX_OBJ_TEXT, obj_id, b"".join(parts))


def _cdx_node_object(element):
    obj_id = int(element.get("id", "0"))
    parts = []
    if p := element.get("p"):
        parts.append(_cdx_prop(CDX_PROP_2D_POSITION, _cdx_point2d(p)))
    if node_type := element.get("NodeType"):
        if node_type not in CDX_NODE_TYPES:
            raise ValueError(f"无法保留 ChemDraw 节点类型 {node_type}。")
        parts.append(_cdx_prop(CDX_PROP_NODE_TYPE, struct.pack("<h", CDX_NODE_TYPES[node_type])))
    if elem := element.get("Element"):
        parts.append(_cdx_prop(CDX_PROP_NODE_ELEMENT, struct.pack("<h", int(elem))))
    if isotope := element.get("Isotope"):
        parts.append(_cdx_prop(CDX_PROP_ATOM_ISOTOPE, struct.pack("<h", int(isotope))))
    if charge := element.get("Charge"):
        parts.append(_cdx_prop(CDX_PROP_ATOM_CHARGE, struct.pack("<b", int(charge))))
    if radical := element.get("Radical"):
        rad_val = CDX_RADICAL_MAP.get(radical, int(radical) if radical.isdigit() else 0)
        parts.append(_cdx_prop(CDX_PROP_ATOM_RADICAL, struct.pack("<B", rad_val)))
    if hydrogens := element.get("NumHydrogens"):
        parts.append(_cdx_prop(CDX_PROP_ATOM_NUM_HYDROGENS, struct.pack("<H", int(hydrogens))))
    if nickname := element.get("GenericNickname"):
        parts.append(_cdx_prop(CDX_PROP_ATOM_GENERIC_NICKNAME, b"\x00\x00" + nickname.encode("ascii")))
    if stereo := element.get("EnhancedStereoType"):
        if stereo not in CDX_ENHANCED_STEREO_TYPES:
            raise ValueError(f"无法保留 ChemDraw 立体化学类型 {stereo}。")
        parts.append(_cdx_prop(CDX_PROP_ATOM_ENHANCED_STEREO_TYPE, bytes([CDX_ENHANCED_STEREO_TYPES[stereo]])))
        if stereo in {"And", "Or"}:
            group = int(element.get("EnhancedStereoGroupNum", "0"))
            if not 1 <= group <= 0xFFFF:
                raise ValueError("ChemDraw 立体化学分组编号无效。")
            parts.append(_cdx_prop(CDX_PROP_ATOM_ENHANCED_STEREO_GROUP, struct.pack("<H", group)))
    for child in element.findall("t"):
        parts.append(_cdx_text_object(child))
    return _cdx_obj(CDX_OBJ_NODE, obj_id, b"".join(parts))


def _cdx_bond_object(element):
    obj_id = int(element.get("id", "0"))
    parts = []
    if begin := element.get("B"):
        parts.append(_cdx_prop(CDX_PROP_BOND_BEGIN, struct.pack("<I", int(begin))))
    if end := element.get("E"):
        parts.append(_cdx_prop(CDX_PROP_BOND_END, struct.pack("<I", int(end))))
    if order := element.get("Order"):
        if order not in CDX_BOND_ORDER_MAP:
            raise ValueError(f"无法保留 ChemDraw 键级 {order}。")
        parts.append(_cdx_prop(CDX_PROP_BOND_ORDER, struct.pack("<H", CDX_BOND_ORDER_MAP[order])))
    if display := element.get("Display"):
        display_val = CDX_BOND_DISPLAY_MAP.get(display, 0)
        parts.append(_cdx_prop(CDX_PROP_BOND_DISPLAY, struct.pack("<h", display_val)))
    if crossing := element.get("CrossingBonds"):
        ids = [int(item) for item in crossing.split() if item]
        if ids:
            parts.append(_cdx_prop(CDX_PROP_BOND_CROSSING_BONDS, b"".join(struct.pack("<I", i) for i in ids)))
    return _cdx_obj(CDX_OBJ_BOND, obj_id, b"".join(parts))


def _cdx_fragment_object(element):
    obj_id = int(element.get("id", "0"))
    parts = []
    for child in element:
        if child.tag == "n":
            parts.append(_cdx_node_object(child))
        elif child.tag == "b":
            parts.append(_cdx_bond_object(child))
    return _cdx_obj(CDX_OBJ_FRAGMENT, obj_id, b"".join(parts))


def _cdx_curve_object(element):
    values = element.attrib["CurvePoints"].split()
    coordinates = zip(values[::2], values[1::2], strict=True)
    payload = struct.pack("<H", len(values) // 2) + b"".join(_cdx_point2d(f"{x} {y}") for x, y in coordinates)
    return _cdx_obj(CDX_OBJ_CURVE, int(element.attrib["id"]), _cdx_prop(CDX_PROP_CURVE_POINTS, payload))


def _cdx_page_object(element):
    obj_id = int(element.get("id", "0"))
    parts = []
    if bbox := element.get("BoundingBox"):
        parts.append(_cdx_prop(CDX_PROP_BOUNDING_BOX, _cdx_rect(bbox)))
    for child in element:
        if child.tag == "fragment":
            parts.append(_cdx_fragment_object(child))
        elif child.tag == "t":
            parts.append(_cdx_text_object(child))
        elif child.tag == "curve":
            parts.append(_cdx_curve_object(child))
    return _cdx_obj(CDX_OBJ_PAGE, obj_id, b"".join(parts))


def cdxml_to_cdx(data):
    """Serialize MarkushLab CDXML bytes into a binary ChemDraw CDX (VjCD0100) document."""
    root = ET.fromstring(data)
    pages = root.findall("page")
    if root.tag != "CDXML" or not pages:
        raise ValueError("ChemDraw 图缺少文档页。")
    parts = [
        _cdx_prop(CDX_PROP_FONT_TABLE, _cdx_font_table()),
        _cdx_prop(CDX_PROP_COLOR_TABLE, _cdx_color_table()),
    ]
    if bbox := root.get("BoundingBox"):
        parts.append(_cdx_prop(CDX_PROP_BOUNDING_BOX, _cdx_rect(bbox)))
    if bond_length := root.get("BondLength"):
        parts.append(_cdx_prop(CDX_PROP_BOND_LENGTH, struct.pack("<i", _cdx_coord(bond_length))))
    for page in pages:
        parts.append(_cdx_page_object(page))
    return CDX_HEADER + _cdx_obj(CDX_OBJ_DOCUMENT, int(root.get("id", "0")), b"".join(parts)) + CDX_END_OBJECT


def _verify_drawing(cdx, data):
    """Read the binary object tree against the original XML, before committing to OLE.

    A valid CDX header or successful zip round trip cannot detect a swapped
    drawing, incorrect chemical properties or reversed attachment coordinates.
    Only the small subset of CDX emitted by this module is accepted.
    """
    error = "ChemDraw 对象与原图的原子、连接、标号或位置不一致。"
    tags = {"CDXML": CDX_OBJ_DOCUMENT, "page": CDX_OBJ_PAGE, "fragment": CDX_OBJ_FRAGMENT,
            "n": CDX_OBJ_NODE, "b": CDX_OBJ_BOND, "t": CDX_OBJ_TEXT, "curve": CDX_OBJ_CURVE}
    offset = len(CDX_HEADER)

    def read(fmt):
        nonlocal offset
        result = struct.unpack_from(fmt, cdx, offset)
        offset += struct.calcsize(fmt)
        return result

    def check(node):
        nonlocal offset
        kind, identity = read("<HI")
        if (kind, identity) != (tags[node.tag], int(node.get("id", "0"))):
            raise ValueError(error)
        props = {}
        while True:
            tag, = read("<H")
            if tag == 0 or tag & 0x8000:
                offset -= 2
                break
            length, = read("<H")
            if length == 0xFFFF:
                length, = read("<I")
            if tag in props or length > len(cdx)-offset:
                raise ValueError(error)
            props[tag] = cdx[offset:offset+length]
            offset += length

        def number(code, value, signed=False):
            if code in props or value is not None:
                if value is None or int.from_bytes(props[code], "little", signed=signed) != int(value):
                    raise ValueError(error)

        if node.get("BoundingBox") and props.get(CDX_PROP_BOUNDING_BOX) != _cdx_rect(node.get("BoundingBox")):
            raise ValueError(error)
        if node.get("BondLength"):
            number(CDX_PROP_BOND_LENGTH, _cdx_coord(node.get("BondLength")))
        if node.get("p"):
            x, y = map(float, node.get("p").split())
            if struct.unpack("<ii", props[CDX_PROP_2D_POSITION]) != (round(y * 65536), round(x * 65536)):
                raise ValueError(error)
        if node.tag == "n":
            number(CDX_PROP_NODE_ELEMENT, node.get("Element"))
            number(CDX_PROP_NODE_TYPE, CDX_NODE_TYPES.get(node.get("NodeType")))
            number(CDX_PROP_ATOM_CHARGE, node.get("Charge"), signed=True)
            number(CDX_PROP_ATOM_ISOTOPE, node.get("Isotope"))
            number(CDX_PROP_ATOM_NUM_HYDROGENS, node.get("NumHydrogens"))
            number(CDX_PROP_ATOM_ENHANCED_STEREO_TYPE, CDX_ENHANCED_STEREO_TYPES.get(node.get("EnhancedStereoType")))
            if node.get("EnhancedStereoType") in ("And", "Or"):
                number(CDX_PROP_ATOM_ENHANCED_STEREO_GROUP, node.get("EnhancedStereoGroupNum"))
            if props.get(CDX_PROP_ATOM_GENERIC_NICKNAME, b"") != (
                    b"\0\0" + node.get("GenericNickname").encode("ascii") if node.get("GenericNickname") else b""):
                raise ValueError(error)
        elif node.tag == "b":
            number(CDX_PROP_BOND_BEGIN, node.get("B"))
            number(CDX_PROP_BOND_END, node.get("E"))
            number(CDX_PROP_BOND_ORDER, CDX_BOND_ORDER_MAP.get(node.get("Order")))
            number(CDX_PROP_BOND_DISPLAY, CDX_BOND_DISPLAY_MAP.get(node.get("Display")))
        elif node.tag == "t":
            payload = props[CDX_PROP_TEXT]
            count, = struct.unpack_from("<H", payload)
            if payload[2+10*count:].decode("utf-8") != "".join(node.itertext()):
                raise ValueError(error)
        elif node.tag == "curve":
            points = node.get("CurvePoints").split()
            actual = props[CDX_PROP_CURVE_POINTS]
            count, = struct.unpack_from("<H", actual)
            if (count*2 != len(points) or list(struct.iter_unpack("<ii", actual[2:])) !=
                    [(round(float(y)*65536),round(float(x)*65536)) for x,y in zip(points[::2],points[1::2])]):
                raise ValueError(error)
        for child in node:
            if child.tag in tags:
                check(child)
        if read("<H") != (0,):
            raise ValueError(error)

    try:
        check(ET.fromstring(data))
        if not cdx.startswith(CDX_HEADER) or cdx[offset:] != CDX_END_OBJECT:
            raise ValueError(error)
    except (struct.error, KeyError, ET.ParseError) as exc:
        raise ValueError(error) from exc


def read_cdx_stream(content):
    """Follow the CFB v3 CONTENTS directory entry, including after Word reorders sectors.

    This reader is intentionally limited to MarkushLab's flat, three-stream
    ChemDraw storages. Never scan unused sectors for an apparent CDX header.
    """
    error = "Word 中的 ChemDraw 对象缺少完整的结构数据流。"
    end = 0xFFFFFFFE
    if (len(content) < 1024 or len(content) % 512 or content[:8] != bytes.fromhex("d0cf11e0a1b11ae1")
            or struct.unpack_from("<4H",content,26) != (3,0xFFFE,9,6)):
        raise ValueError(error)
    count, directory, _, cutoff, mini_start, mini_count = struct.unpack_from("<6I", content, 44)
    if not 1 <= count <= 109 or cutoff != 4096:
        raise ValueError(error)

    def sector(i):
        if i >= len(content)//512-1:
            raise ValueError(error)
        return content[(i+1)*512:(i+2)*512]

    fat = struct.unpack(f"<{count*128}I", b"".join(sector(i) for i in struct.unpack_from(f"<{count}I",content,76)))

    def chain(start, size, links=fat, pool=None):
        unit = 512 if pool is None else 64
        if size > len(content):
            raise ValueError(error)
        result = bytearray()
        while len(result) < size:
            if start >= len(links) or (pool is not None and (start+1)*unit > len(pool)):
                raise ValueError(error)
            result.extend(sector(start) if pool is None else pool[start*unit:(start+1)*unit])
            start = links[start]
        if start != end:
            raise ValueError(error)
        return bytes(result[:size])

    entries = chain(directory, 512)
    if entries[66] != 5 or entries[80:96] != CHEMDRAW_OLE_CLSID:
        raise ValueError(error)
    targets = [i for i in (128,256,384) if entries[i:i+18] == "CONTENTS\0".encode("utf-16le")
               and entries[i+64:i+67] == b"\x12\0\x02"]
    if len(targets) != 1:
        raise ValueError(error)
    start, size = struct.unpack_from("<IQ", entries, targets[0]+116)
    if size >= cutoff:
        cdx = chain(start, size)
    else:
        mini = chain(mini_start, mini_count*512)
        pool = chain(*struct.unpack_from("<IQ", entries, 116))
        cdx = chain(start, size, struct.unpack(f"<{len(mini)//4}I",mini), pool)
    if not cdx.startswith(CDX_HEADER + struct.pack("<H", CDX_OBJ_DOCUMENT)) or not cdx.endswith(CDX_END_OBJECT):
        raise ValueError(error)
    return cdx


def _cfbf_dir_entry(name, obj_type, color, left_id, right_id, child_id, start_sector, size, clsid=b"\x00" * 16):
    encoded = name.encode("utf-16le") + b"\x00\x00"
    if len(encoded) > 64:
        raise ValueError("OLE stream name exceeds 31 characters.")
    return (
        encoded.ljust(64, b"\x00")
        + struct.pack("<HBBIII", len(encoded), obj_type, color, left_id, right_id, child_id)
        + clsid
        + struct.pack("<IQQIQ", 0, 0, 0, start_sector, size)
    )


def _compobj_stream():
    def ansi_field(text):
        raw = text.encode("ascii") + b"\x00"
        return struct.pack("<I", len(raw)) + raw

    def utf16_field(text):
        raw = text.encode("utf-16le") + b"\x00\x00"
        return struct.pack("<I", len(raw)) + raw

    return (
        struct.pack("<HHII", 0x0001, 0xFFFE, 0x00000A03, 0xFFFFFFFF)
        + CHEMDRAW_OLE_CLSID
        + ansi_field(CHEMDRAW_USER_TYPE)
        + struct.pack("<I", 0)
        + ansi_field(CHEMDRAW_OLE_PROGID)
        + struct.pack("<I", 0x71B239F4)
        + utf16_field(CHEMDRAW_USER_TYPE)
        + struct.pack("<I", 0)
        + utf16_field(CHEMDRAW_OLE_PROGID)
    )


def pack_chemdraw_ole(cdx_bytes):
    """Wrap binary CDX bytes in an OLE2 Compound File (CFBF v3) for ChemDraw.Document.6.0."""
    sector_size = 512
    mini_sector_size = 64
    mini_cutoff = 4096
    freesect = 0xFFFFFFFF
    endofchain = 0xFFFFFFFE
    fatsect = 0xFFFFFFFD
    nostream = 0xFFFFFFFF

    ole_stream = struct.pack("<IIIII", 0x02000001, 0, 0, 0, 0)
    compobj_stream = _compobj_stream()
    streams = (
        ("\x01Ole", ole_stream),
        ("\x01CompObj", compobj_stream),
        ("CONTENTS", cdx_bytes),
    )

    mini_chunks = []
    minifat = []
    stream_meta = {}
    for name, payload in streams:
        if len(payload) < mini_cutoff:
            if not payload:
                stream_meta[name] = (endofchain, 0)
                continue
            start_mini = len(minifat)
            count = (len(payload) + mini_sector_size - 1) // mini_sector_size
            padded = payload.ljust(count * mini_sector_size, b"\x00")
            mini_chunks.append(padded)
            for idx in range(count):
                minifat.append(start_mini + idx + 1 if idx + 1 < count else endofchain)
            stream_meta[name] = (start_mini, len(payload))

    sectors = [b"\x00" * sector_size]  # Sector 0 reserved for Directory entries.
    fat = [endofchain]

    def alloc_chain(raw):
        if not raw:
            return endofchain
        start = len(sectors)
        count = (len(raw) + sector_size - 1) // sector_size
        padded = raw.ljust(count * sector_size, b"\x00")
        for idx in range(count):
            sectors.append(padded[idx * sector_size:(idx + 1) * sector_size])
            fat.append(start + idx + 1 if idx + 1 < count else endofchain)
        return start

    mini_stream_bytes = b"".join(mini_chunks)
    root_start = alloc_chain(mini_stream_bytes)

    if minifat:
        minifat_count = (len(minifat) + 127) // 128
        padded_minifat = minifat + [freesect] * (minifat_count * 128 - len(minifat))
        minifat_bytes = struct.pack(f"<{len(padded_minifat)}I", *padded_minifat)
        minifat_start = alloc_chain(minifat_bytes)
    else:
        minifat_start = endofchain
        minifat_count = 0

    for name, payload in streams:
        if len(payload) >= mini_cutoff:
            stream_meta[name] = (alloc_chain(payload), len(payload))

    num_fat = 1
    while num_fat * 128 < len(fat) + num_fat:
        num_fat += 1
    if num_fat > 109:
        raise ValueError("ChemDraw 对象体积超出单个 OLE 容器限制。")
    fat_sector_ids = [len(sectors) + i for i in range(num_fat)]
    fat.extend([fatsect] * num_fat)
    fat.extend([freesect] * (num_fat * 128 - len(fat)))
    fat_bytes = struct.pack(f"<{len(fat)}I", *fat)
    for i in range(num_fat):
        sectors.append(fat_bytes[i * sector_size:(i + 1) * sector_size])

    # CFBF directory RB-tree order (length first, then uppercase UTF-16LE):
    # '\x01Ole' (1) < '\x01CompObj' (2, root) < 'CONTENTS' (3)
    ole_start, ole_size = stream_meta["\x01Ole"]
    comp_start, comp_size = stream_meta["\x01CompObj"]
    cnt_start, cnt_size = stream_meta["CONTENTS"]
    sectors[0] = b"".join((
        _cfbf_dir_entry("Root Entry", 5, 1, nostream, nostream, 2, root_start, len(mini_stream_bytes),
                        clsid=CHEMDRAW_OLE_CLSID),
        _cfbf_dir_entry("\x01Ole", 2, 0, nostream, nostream, nostream, ole_start, ole_size),
        _cfbf_dir_entry("\x01CompObj", 2, 1, 1, 3, nostream, comp_start, comp_size),
        _cfbf_dir_entry("CONTENTS", 2, 0, nostream, nostream, nostream, cnt_start, cnt_size),
    ))

    difat = fat_sector_ids + [freesect] * (109 - num_fat)
    header = (
        b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1"
        + b"\x00" * 16
        + struct.pack("<HHHHH", 0x003E, 0x0003, 0xFFFE, 9, 6)
        + b"\x00" * 6
        + struct.pack("<IIIIIIIII", 0, num_fat, 0, 0, mini_cutoff, minifat_start, minifat_count, endofchain, 0)
        + struct.pack("<109I", *difat)
    )
    return header + b"".join(sectors)


def _vml_shapetype():
    xml = (
        f'<v:shapetype xmlns:v="{V_NS}" xmlns:o="{O_NS}" id="_x0000_t75" coordsize="21600,21600" '
        'o:spt="75" o:preferrelative="t" path="m@4@5l@4@11@9@11@9@5xe" filled="f" stroked="f">'
        '<v:stroke joinstyle="miter"/>'
        '<v:formulas>'
        '<v:f eqn="if lineDrawn pixelLineWidth 0"/>'
        '<v:f eqn="sum @0 1 0"/>'
        '<v:f eqn="sum 0 0 @1"/>'
        '<v:f eqn="prod @2 1 2"/>'
        '<v:f eqn="prod @3 21600 pixelWidth"/>'
        '<v:f eqn="prod @3 21600 pixelHeight"/>'
        '<v:f eqn="sum @0 0 1"/>'
        '<v:f eqn="prod @6 1 2"/>'
        '<v:f eqn="prod @7 21600 pixelWidth"/>'
        '<v:f eqn="sum @8 21600 0"/>'
        '<v:f eqn="prod @7 21600 pixelHeight"/>'
        '<v:f eqn="sum @10 21600 0"/>'
        '</v:formulas>'
        '<v:path o:extrusionok="f" gradientshapeok="t" o:connecttype="rect"/>'
        '<o:lock v:ext="edit" aspectratio="t"/>'
        '</v:shapetype>'
    )
    return LET.fromstring(xml.encode("utf-8"))


def _build_ole_run(shape_id, object_id, img_rid, ole_rid, width_pt, height_pt, *, description="", include_shapetype=False):
    run = LET.Element(f"{{{W_NS}}}r")
    obj = LET.SubElement(
        run,
        f"{{{W_NS}}}object",
        {
            f"{{{W_NS}}}dxaOrig": str(max(1, int(round(width_pt * 20)))),
            f"{{{W_NS}}}dyaOrig": str(max(1, int(round(height_pt * 20)))),
        },
    )
    if include_shapetype:
        obj.append(_vml_shapetype())
    shape_attrs = {
        "id": shape_id,
        "type": "#_x0000_t75",
        "style": f"width:{width_pt:.2f}pt;height:{height_pt:.2f}pt",
        f"{{{O_NS}}}ole": "",
    }
    if description:
        shape_attrs["alt"] = description
    shape = LET.SubElement(obj, f"{{{V_NS}}}shape", shape_attrs)
    LET.SubElement(shape, f"{{{V_NS}}}imagedata", {f"{{{R_NS}}}id": img_rid, f"{{{O_NS}}}title": ""})
    LET.SubElement(
        obj,
        f"{{{O_NS}}}OLEObject",
        {
            "Type": "Embed",
            "ProgID": CHEMDRAW_OLE_PROGID,
            "ShapeID": shape_id,
            "DrawAspect": "Content",
            "ObjectID": object_id,
            f"{{{R_NS}}}id": ole_rid,
        },
    )
    return run


def _replace_marker_run(doc_root, marker, replacement_run):
    for text_el in doc_root.findall(f".//{{{W_NS}}}t"):
        text = text_el.text or ""
        if marker not in text:
            continue
        run = text_el.getparent()
        parent = run.getparent()
        index = list(parent).index(run)
        before, after = text.split(marker, 1)
        if not before and not after and len(run) == 1:
            parent.remove(run)
            parent.insert(index, replacement_run)
            return True
        insert_at = index
        if before:
            before_run = LET.Element(f"{{{W_NS}}}r")
            before_t = LET.SubElement(before_run, f"{{{W_NS}}}t")
            before_t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
            before_t.text = before
            parent.insert(insert_at, before_run)
            insert_at += 1
        parent.insert(insert_at, replacement_run)
        insert_at += 1
        if after:
            after_run = LET.Element(f"{{{W_NS}}}r")
            after_t = LET.SubElement(after_run, f"{{{W_NS}}}t")
            after_t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
            after_t.text = after
            parent.insert(insert_at, after_run)
        parent.remove(run)
        return True
    return False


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
        self._sealed = None

    def draw(self, doc, mol, width, height, inches, *, monochrome=False, x_sites=0, substituent=False,
             paragraph=None, legend="", description=""):
        # Our binary CDX nickname encoding is ASCII. Keep the whole document
        # on the image path rather than substituting a number or a fixed atom.
        if any(not atom.GetAtomicNum() and not site_display_name(atom).isascii() for atom in mol.GetAtoms()):
            raise ValueError("含中文变量名的通式请使用图片版 Word。")
        inline_fragment = substituent and paragraph is not None
        atom_pixels = [] if inline_fragment and not legend else None
        preview_png, px_w, px_h = render_structure_png(
            mol, width, height, monochrome=monochrome, x_sites=x_sites, substituent=substituent,
            inline_fragment=inline_fragment, legend=legend, atom_pixels=atom_pixels,
        )
        if inline_fragment:
            inches = fragment_inches(px_w, paragraph, px_h)
        data = cdxml(mol, x_sites=x_sites, substituent=substituent, legend=legend,
                     anonymous_cuts=substituent,
                     inline_frame=(atom_pixels, px_w, px_h, inches*72/px_w) if atom_pixels else None)
        if not substituent:
            try:
                _check_variable_nodes(mol, x_sites, data)
            except (ValueError, ET.ParseError, RuntimeError) as exc:
                raise DrawingIntegrityError(str(exc)) from exc
        width_pt = inches * 72.0
        height_pt = width_pt * (px_h / px_w) if px_w else inches * 72.0 * height / width
        marker = f"{self.marker_prefix}{len(self.files) + 1:04d}__"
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


class _EmbeddingAudit:
    """Compare the saved package with the template and the original in-memory assets."""

    def __init__(self, template, sources):
        self.sources = sources
        self.paragraphs = self._paragraphs(template, {})
        self.figures = {}
        self.parts = {}

    @staticmethod
    def _paragraphs(root, markers):
        # XML order includes table cells, even when figures were drawn out of order.
        w = f"{{{W_NS}}}"
        tokens = {w + "tab": "\t", w + "br": "\n", w + "cr": "\n", w + "drawing": "\0", w + "pict": "\0"}

        def read(node):
            if node.tag == w + "t":
                return node.text or ""
            return markers.get(node, tokens.get(node.tag, ""))

        return ["".join(map(read, paragraph.iter())) for paragraph in root.iter(w + "p")]

    def check(self, archive, root, relationships):
        w, v, o, rid = f"{{{W_NS}}}", f"{{{V_NS}}}", f"{{{O_NS}}}", f"{{{R_NS}}}id"
        rels = {rel.get("Id"): rel for rel in relationships}
        names = archive.namelist()
        if len(rels) != len(relationships) or len(set(names)) != len(names):
            raise ValueError("Word 结构图存在重复的文件或关系。")
        for key, (kind, target, content) in self.parts.items():
            rel = rels.get(key)
            if (rel is None or rel.tag != f"{{{REL_NS}}}Relationship" or rel.get("Type") != kind
                    or rel.get("TargetMode", "Internal") != "Internal" or rel.get("Target") != target):
                raise ValueError("Word 结构图的文件关系与原图不一致。")
            if kind == IMAGE_REL_TYPE and archive.read("word/" + target) != content:
                raise ValueError("Word 结构图的预览图片与原图不一致。")

        if any(len(root.findall(".//" + tag)) != len(self.figures)
               for tag in (w + "object", v + "shape", v + "imagedata")):
            raise ValueError("Word 结构图数量与模板不一致。")
        markers = {}
        for obj in root.iter(w + "object"):
            shape = obj.find(v + "shape")
            image = obj.find(v + "shape/" + v + "imagedata")
            ole = obj.find(o + "OLEObject")
            if shape is None or image is None or ole is None or ole.get(rid) not in self.figures:
                raise ValueError("Word 结构图缺少预览图或嵌入对象。")
            marker, shape_id, object_id, img_rid, description = self.figures[ole.get(rid)]
            if (shape.get("id") != shape_id or ole.get("ShapeID") != shape_id or ole.get("ObjectID") != object_id
                    or ole.get("DrawAspect") != "Content" or image.get(rid) != img_rid
                    or shape.get("alt", "") != description):
                raise ValueError("Word 结构图的描述、预览图或嵌入对象不匹配。")
            source_tag, image_digest, original = self.sources[marker]
            preview = archive.read("word/" + rels[img_rid].get("Target"))
            if source_tag != description or sha256(preview).digest() != image_digest:
                raise DrawingIntegrityError("Word 预览图与原始取值归属不一致。")
            if original is not None:
                embedded = archive.read("word/" + rels[ole.get(rid)].get("Target"))
                read_fragment(read_cdx_stream(embedded), original)
            markers[obj] = marker
        if self._paragraphs(root, markers) != self.paragraphs:
            raise ValueError("Word 封装后的正文或结构图位置与模板不一致。")


def verify_word(data, figure_count, *, _audit=None):
    message = "导出的 Word 缺少可编辑 ChemDraw 对象。"
    document_classes = {document.casefold() for _, document in CHEMDRAW_PROGRAM_IDS}
    try:
        with ZipFile(io.BytesIO(data)) as archive:
            body = archive.read("word/document.xml")
            root = ET.fromstring(body)
            objects = root.findall(f".//{{{O_NS}}}OLEObject")
            relationships = ET.fromstring(archive.read("word/_rels/document.xml.rels"))
            rid = f"{{{R_NS}}}id"
            relations = {item.get("Id"): item.get("Target", "")
                         for item in relationships
                         if item.get("Type") == OLE_REL_TYPE and item.get("TargetMode","Internal") == "Internal"}
            targets = [relations.get(item.get(rid), "") for item in objects]
            if not all(targets):
                raise ValueError("Word 结构图的文件关系与原图不一致。")
            if (len(objects) != figure_count or len(set(targets)) != figure_count
                    or any(item.get("ProgID", "").casefold() not in document_classes or item.get("Type") != "Embed"
                           for item in objects)
                    or EditableFigures.marker_prefix.encode() in body):
                raise ValueError(message)
            for obj, target in zip(objects, targets, strict=True):
                if not target.startswith("embeddings/"):
                    raise ValueError(message)
                content = archive.read("word/" + target)
                if _audit is not None and content != _audit.parts[obj.get(rid)][2]:
                    raise ValueError("Word 中的 ChemDraw 对象内容与原图不一致。")
                if _audit is None:
                    read_cdx_stream(content)
            if _audit is not None:
                _audit.check(archive, root, relationships)
            else:
                images = {r.get("Id"):r.get("Target","") for r in relationships if r.get("Type")==IMAGE_REL_TYPE
                          and r.get("TargetMode","Internal")=="Internal"}
                drawings = root.findall(f".//{{{W_NS}}}object")
                if len(drawings)!=figure_count or len({r.get("Id") for r in relationships})!=len(relationships):
                    raise ValueError(message)
                for drawing, obj in zip(drawings, objects, strict=True):
                    shape = drawing.find(f"{{{V_NS}}}shape")
                    image = drawing.find(f"{{{V_NS}}}shape/{{{V_NS}}}imagedata")
                    if (shape is None or image is None or shape.get("id")!=obj.get("ShapeID")
                            or drawing.find(f"{{{O_NS}}}OLEObject") is not obj
                            or not archive.read("word/" + images[image.get(rid)])):
                        raise ValueError(message)
    except (BadZipFile, ET.ParseError, KeyError) as exc:
        raise ValueError(message) from exc
