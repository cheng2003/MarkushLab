"""Encode the emitted CDXML subset and compare the binary object tree to its source."""

import struct
from xml.etree import ElementTree as ET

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

CDX_NODE_TYPES = {
    "Unspecified": 0,
    "Element": 1,
    "GenericNickname": 7,
    "ExternalConnectionPoint": 12,
}
CDX_ENHANCED_STEREO_TYPES = {
    "Unspecified": 0,
    "None": 1,
    "Absolute": 2,
    "Or": 3,
    "And": 4,
}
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
    return struct.pack(
        "<iiii",
        _cdx_coord(top),
        _cdx_coord(left),
        _cdx_coord(bottom),
        _cdx_coord(right),
    )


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
        parts.append(
            _cdx_prop(
                CDX_PROP_ATOM_ENHANCED_STEREO_TYPE,
                bytes([CDX_ENHANCED_STEREO_TYPES[stereo]]),
            )
        )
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
            parts.append(
                _cdx_prop(
                    CDX_PROP_BOND_CROSSING_BONDS,
                    b"".join(struct.pack("<I", i) for i in ids),
                )
            )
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
    return _cdx_obj(
        CDX_OBJ_CURVE,
        int(element.attrib["id"]),
        _cdx_prop(CDX_PROP_CURVE_POINTS, payload),
    )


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


def verify_drawing(cdx, data):
    """Read the binary object tree against the original XML, before committing to OLE.

    A valid CDX header or successful zip round trip cannot detect a swapped
    drawing, incorrect chemical properties or reversed attachment coordinates.
    Only the small subset of CDX emitted by this module is accepted.
    """
    error = "ChemDraw 对象与原图的原子、连接、标号或位置不一致。"
    tags = {
        "CDXML": CDX_OBJ_DOCUMENT,
        "page": CDX_OBJ_PAGE,
        "fragment": CDX_OBJ_FRAGMENT,
        "n": CDX_OBJ_NODE,
        "b": CDX_OBJ_BOND,
        "t": CDX_OBJ_TEXT,
        "curve": CDX_OBJ_CURVE,
    }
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
            (tag,) = read("<H")
            if tag == 0 or tag & 0x8000:
                offset -= 2
                break
            (length,) = read("<H")
            if length == 0xFFFF:
                (length,) = read("<I")
            if tag in props or length > len(cdx) - offset:
                raise ValueError(error)
            props[tag] = cdx[offset : offset + length]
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
            if struct.unpack("<ii", props[CDX_PROP_2D_POSITION]) != (
                round(y * 65536),
                round(x * 65536),
            ):
                raise ValueError(error)
        if node.tag == "n":
            number(CDX_PROP_NODE_ELEMENT, node.get("Element"))
            number(CDX_PROP_NODE_TYPE, CDX_NODE_TYPES.get(node.get("NodeType")))
            number(CDX_PROP_ATOM_CHARGE, node.get("Charge"), signed=True)
            number(CDX_PROP_ATOM_ISOTOPE, node.get("Isotope"))
            number(CDX_PROP_ATOM_NUM_HYDROGENS, node.get("NumHydrogens"))
            number(
                CDX_PROP_ATOM_ENHANCED_STEREO_TYPE,
                CDX_ENHANCED_STEREO_TYPES.get(node.get("EnhancedStereoType")),
            )
            if node.get("EnhancedStereoType") in ("And", "Or"):
                number(
                    CDX_PROP_ATOM_ENHANCED_STEREO_GROUP,
                    node.get("EnhancedStereoGroupNum"),
                )
            if props.get(CDX_PROP_ATOM_GENERIC_NICKNAME, b"") != (
                b"\0\0" + node.get("GenericNickname").encode("ascii") if node.get("GenericNickname") else b""
            ):
                raise ValueError(error)
        elif node.tag == "b":
            number(CDX_PROP_BOND_BEGIN, node.get("B"))
            number(CDX_PROP_BOND_END, node.get("E"))
            number(CDX_PROP_BOND_ORDER, CDX_BOND_ORDER_MAP.get(node.get("Order")))
            number(CDX_PROP_BOND_DISPLAY, CDX_BOND_DISPLAY_MAP.get(node.get("Display")))
        elif node.tag == "t":
            payload = props[CDX_PROP_TEXT]
            (count,) = struct.unpack_from("<H", payload)
            if payload[2 + 10 * count :].decode("utf-8") != "".join(node.itertext()):
                raise ValueError(error)
        elif node.tag == "curve":
            points = node.get("CurvePoints").split()
            actual = props[CDX_PROP_CURVE_POINTS]
            (count,) = struct.unpack_from("<H", actual)
            if count * 2 != len(points) or list(struct.iter_unpack("<ii", actual[2:])) != [
                (round(float(y) * 65536), round(float(x) * 65536)) for x, y in zip(points[::2], points[1::2])
            ]:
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
