"""Read the serialized Stage 1 DOCX back in document order, including tables."""
from hashlib import sha256
from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from docx.oxml.ns import qn
from docx.opc.constants import RELATIONSHIP_TYPE as RT


# Preserve each drawing's position in the visible prose without substituting
# its alternative text. Identical images can carry different internal labels.
_PICTURE = "\ufffc"


def _expected(prefix, blocks):
    for text in prefix:
        yield text, ()
    for block in blocks:
        if block["kind"] == "formula":
            yield _PICTURE, ("",)
            yield block["label"], ()
        elif block["kind"] == "fixed":
            for figure in block["figures"]:
                yield figure["label"], ()
                yield _PICTURE, ("",)
        elif block.get("display_parts"):
            visible, original, labels = [], [], []
            for part in block["display_parts"]:
                if "text" in part:
                    visible.append(part["text"])
                    original.append(part["text"])
                else:
                    for entry in part["structures"]:
                        visible.append(_PICTURE + entry["separator"])
                        original.append(entry["label"] + entry["separator"])
                        labels.append(entry["label"])
            if "".join(original) != block["text"]:
                raise ValueError("Word 正文的图文引用与核验结果不一致，无法导出。")
            yield "".join(visible), tuple(labels)
        else:
            yield block["text"], ()


class WordCheck:
    """Record the requested images before the renderer can reorder or remove them."""

    def __init__(self, draw):
        self._draw = draw
        self.images = []
        self.markers = {}

    def draw(self, *args, **kwargs):
        paragraph = self._draw(*args, **kwargs)
        description = kwargs.get("description", "")
        # The editable export replaces each opaque marker with its OLE object
        # only after the template has been saved and checked.
        figures = getattr(self._draw, "__self__", None)
        if hasattr(figures, "marker_prefix"):
            marker = figures.files[-1][0]
            self.markers[marker] = description
            self.images.append((marker, description))
        else:
            pictures = paragraph._p.xpath(".//a:blip")
            if not pictures:
                raise ValueError("Word 正文的片段图或通式图缺失。")
            image_id = pictures[-1].get(qn("r:embed"))
            blob = paragraph.part.related_parts[image_id].blob
            self.images.append((sha256(blob).digest(), description))
        return paragraph

    def _read(self, archive):
        root = ET.fromstring(archive.read("word/document.xml"))
        rels = ET.fromstring(archive.read("word/_rels/document.xml.rels"))
        targets = {r.get("Id"):r.get("Target") for r in rels if r.get("Type") == RT.IMAGE
                   and r.get("TargetMode", "Internal") == "Internal"}
        if len({item.get("Id") for item in rels}) != len(rels) or len(set(archive.namelist())) != len(archive.namelist()):
            raise ValueError("Word 正文存在重复的文件或图片关系。")
        digests, images, rows = {}, [], []
        for paragraph in root.iter(qn("w:p")):
            before = len(images)
            text = []
            for node in paragraph.iter():
                if node.tag == qn("w:t"):
                    value = node.text or ""
                    if value in self.markers:
                        images.append((value, self.markers[value]))
                        value = _PICTURE
                    text.append(value)
                elif node.tag == qn("w:drawing"):
                    label, = node.iter(qn("wp:docPr"))
                    blip, = node.iter(qn("a:blip"))
                    target = targets[blip.get(qn("r:embed"))]
                    if target not in digests:
                        digests[target] = sha256(archive.read("word/" + target)).digest()
                    description = label.get("descr", "")
                    images.append((digests[target], description))
                    text.append(_PICTURE)
                elif node.tag in (qn("w:vanish"), qn("w:webHidden"), qn("w:specVanish")):
                    if node.get(qn("w:val"), "1") not in {"0", "false", "off"}:
                        raise ValueError("Word 正文含有隐藏内容。")
                elif node.tag == qn("w:tab"):
                    text.append("\t")
                elif node.tag in (qn("w:object"), qn("w:pict")):
                    raise ValueError("Word 正文出现了未登记的图形对象。")
            if text or len(images) > before:
                rows.append(("".join(text), tuple(label for _, label in images[before:])))
        return rows, images

    def verify(self, data, prefix, blocks, supplement=()):
        try:
            with ZipFile(BytesIO(data)) as archive:
                rows, images = self._read(archive)
        except (ET.ParseError, BadZipFile, KeyError, ValueError) as error:
            raise ValueError("Word 正文的文字或图片关系无法正常回读。") from error
        if images != self.images:
            raise ValueError("Word 正文的片段图、通式图或排列与画稿不一致，无法导出。")
        # Layout wraps may add soft breaks. Blank cells and Word's terminal
        # paragraph after a table do not carry claims.
        intended = [(text.replace("\r", "").replace("\n", ""), labels)
                    for text, labels in _expected(prefix, blocks) if text or labels]
        intended.extend(supplement)
        if rows != intended:
            raise ValueError("Word 正文的条款、取值、配对或图文顺序与预览不一致，无法导出。")
