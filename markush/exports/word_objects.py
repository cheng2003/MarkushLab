"""Insert Word object runs and audit the saved package against the original assets."""

from hashlib import sha256
import io
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from lxml import etree as LET

from .cdx_audit import DrawingIntegrityError
from .manuscript_audit import require_visible
from .chemdraw_ole import CHEMDRAW_OLE_PROGID

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
V_NS = "urn:schemas-microsoft-com:vml"
O_NS = "urn:schemas-microsoft-com:office:office"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
IMAGE_REL_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"
OLE_REL_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/oleObject"
OLE_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.oleObject"


def _vml_shapetype():
    xml = (
        f'<v:shapetype xmlns:v="{V_NS}" xmlns:o="{O_NS}" id="_x0000_t75" coordsize="21600,21600" '
        'o:spt="75" o:preferrelative="t" path="m@4@5l@4@11@9@11@9@5xe" filled="f" stroked="f">'
        '<v:stroke joinstyle="miter"/>'
        "<v:formulas>"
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
        "</v:formulas>"
        '<v:path o:extrusionok="f" gradientshapeok="t" o:connecttype="rect"/>'
        '<o:lock v:ext="edit" aspectratio="t"/>'
        "</v:shapetype>"
    )
    return LET.fromstring(xml.encode("utf-8"))


def build_ole_run(
    shape_id,
    object_id,
    img_rid,
    ole_rid,
    width_pt,
    height_pt,
    *,
    description="",
    include_shapetype=False,
):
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
    LET.SubElement(
        shape,
        f"{{{V_NS}}}imagedata",
        {f"{{{R_NS}}}id": img_rid, f"{{{O_NS}}}title": ""},
    )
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


def replace_marker_run(doc_root, marker, replacement_run):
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


class EmbeddingAudit:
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
        tokens = {
            w + "tab": "\t",
            w + "br": "\n",
            w + "cr": "\n",
            w + "drawing": "\0",
            w + "pict": "\0",
        }

        def read(node):
            require_visible(node)
            if node.tag == w + "t":
                return node.text or ""
            return markers.get(node, tokens.get(node.tag, ""))

        return ["".join(map(read, paragraph.iter())) for paragraph in root.iter(w + "p")]

    def check(self, archive, root, relationships, *, read_cdx_stream, read_fragment):
        w, v, o, rid = f"{{{W_NS}}}", f"{{{V_NS}}}", f"{{{O_NS}}}", f"{{{R_NS}}}id"
        rels = {rel.get("Id"): rel for rel in relationships}
        names = archive.namelist()
        if len(rels) != len(relationships) or len(set(names)) != len(names):
            raise ValueError("Word 结构图存在重复的文件或关系。")
        for key, (kind, target, content) in self.parts.items():
            rel = rels.get(key)
            if (
                rel is None
                or rel.tag != f"{{{REL_NS}}}Relationship"
                or rel.get("Type") != kind
                or rel.get("TargetMode", "Internal") != "Internal"
                or rel.get("Target") != target
            ):
                raise ValueError("Word 结构图的文件关系与原图不一致。")
            if kind == IMAGE_REL_TYPE and archive.read("word/" + target) != content:
                raise ValueError("Word 结构图的预览图片与原图不一致。")

        if any(
            len(root.findall(".//" + tag)) != len(self.figures)
            for tag in (w + "object", v + "shape", v + "imagedata")
        ):
            raise ValueError("Word 结构图数量与模板不一致。")
        markers = {}
        for obj in root.iter(w + "object"):
            shape = obj.find(v + "shape")
            image = obj.find(v + "shape/" + v + "imagedata")
            ole = obj.find(o + "OLEObject")
            if shape is None or image is None or ole is None or ole.get(rid) not in self.figures:
                raise ValueError("Word 结构图缺少预览图或嵌入对象。")
            marker, shape_id, object_id, img_rid, description = self.figures[ole.get(rid)]
            if (
                shape.get("id") != shape_id
                or ole.get("ShapeID") != shape_id
                or ole.get("ObjectID") != object_id
                or ole.get("DrawAspect") != "Content"
                or image.get(rid) != img_rid
                or shape.get("alt", "") != description
            ):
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


def verify_embedded_word(
    data,
    figure_count,
    *,
    marker_prefix,
    program_ids,
    read_cdx_stream,
    read_fragment,
    audit=None,
):
    """Reopen the packaged Word file and check relationships, assets and placements."""
    message = "导出的 Word 缺少可编辑 ChemDraw 对象。"
    document_classes = {document.casefold() for _, document in program_ids}
    try:
        with ZipFile(io.BytesIO(data)) as archive:
            body = archive.read("word/document.xml")
            root = ET.fromstring(body)
            objects = root.findall(f".//{{{O_NS}}}OLEObject")
            relationships = ET.fromstring(archive.read("word/_rels/document.xml.rels"))
            rid = f"{{{R_NS}}}id"
            relations = {
                item.get("Id"): item.get("Target", "")
                for item in relationships
                if item.get("Type") == OLE_REL_TYPE and item.get("TargetMode", "Internal") == "Internal"
            }
            targets = [relations.get(item.get(rid), "") for item in objects]
            if not all(targets):
                raise ValueError("Word 结构图的文件关系与原图不一致。")
            if (
                len(objects) != figure_count
                or len(set(targets)) != figure_count
                or any(
                    item.get("ProgID", "").casefold() not in document_classes or item.get("Type") != "Embed"
                    for item in objects
                )
                or marker_prefix.encode() in body
            ):
                raise ValueError(message)
            for obj, target in zip(objects, targets, strict=True):
                if not target.startswith("embeddings/"):
                    raise ValueError(message)
                content = archive.read("word/" + target)
                if audit is not None and content != audit.parts[obj.get(rid)][2]:
                    raise ValueError("Word 中的 ChemDraw 对象内容与原图不一致。")
                if audit is None:
                    read_cdx_stream(content)
            if audit is not None:
                audit.check(
                    archive,
                    root,
                    relationships,
                    read_cdx_stream=read_cdx_stream,
                    read_fragment=read_fragment,
                )
            else:
                images = {
                    r.get("Id"): r.get("Target", "")
                    for r in relationships
                    if r.get("Type") == IMAGE_REL_TYPE and r.get("TargetMode", "Internal") == "Internal"
                }
                drawings = root.findall(f".//{{{W_NS}}}object")
                if len(drawings) != figure_count or len({r.get("Id") for r in relationships}) != len(
                    relationships
                ):
                    raise ValueError(message)
                for drawing, obj in zip(drawings, objects, strict=True):
                    shape = drawing.find(f"{{{V_NS}}}shape")
                    image = drawing.find(f"{{{V_NS}}}shape/{{{V_NS}}}imagedata")
                    if (
                        shape is None
                        or image is None
                        or shape.get("id") != obj.get("ShapeID")
                        or drawing.find(f"{{{O_NS}}}OLEObject") is not obj
                        or not archive.read("word/" + images[image.get(rid)])
                    ):
                        raise ValueError(message)
    except (BadZipFile, ET.ParseError, KeyError) as exc:
        raise ValueError(message) from exc
