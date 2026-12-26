"""Verify every in-memory paragraph, cell boundary and referenced picture after DOCX packaging."""
from hashlib import sha256
from io import BytesIO
from posixpath import join, normpath
from zipfile import ZipFile

from defusedxml import ElementTree

_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_CONTAINERS = {_W+t for t in ("body", "tbl", "tr", "tc", "p")}


_HIDDEN = {_W + tag for tag in ("vanish", "webHidden", "specVanish")}


def require_visible(node):
    if node.tag in _HIDDEN and node.get(_W + "val", "1") not in {"0", "false", "off"}:
        raise ValueError("Word 正文含有隐藏内容。")


def _manifest(root, image):
    def visit(node):
        require_visible(node)
        if node.tag in _CONTAINERS:
            yield (node.tag, "begin")
        if node.tag == _W+"t":
            yield ("t", node.text or "")
        if node.tag.endswith("}docPr"):
            yield ("description", node.get("descr"))
        if node.tag.endswith("}blip"):
            rid = node.get(_R+"embed")
            if not rid or node.get(_R+"link"):
                raise ValueError("结构图必须直接嵌入文件。")
            yield ("picture", sha256(image(rid)).digest())
        if node.tag in {_W+"br", _W+"tab", _W+"cr"}:
            yield (node.tag, "")
        for child in node:
            yield from visit(child)
        if node.tag in _CONTAINERS:
            yield (node.tag, "end")
    return tuple(visit(root))


def save_checked(document):
    parts = document.part.related_parts
    expected = _manifest(document._element, lambda rid: parts[rid].blob)
    stream = BytesIO()
    document.save(stream)
    data = stream.getvalue()
    verify_saved(data, expected)
    return data


def verify_saved(data, expected):
    with ZipFile(BytesIO(data)) as archive:
        names = archive.namelist()
        if len(names) != len(set(names)):
            raise ValueError("Word 包中存在重复文件。")
        tree = ElementTree.fromstring(archive.read("word/document.xml"))
        rels = ElementTree.fromstring(archive.read("word/_rels/document.xml.rels"))
        targets = {r.get("Id"): r for r in rels}
        if len(targets) != len(rels):
            raise ValueError("Word 关系编号重复。")

        def read(rid):
            rel = targets.get(rid)
            if rel is None or rel.get("TargetMode") == "External" or not rel.get("Type", "").endswith("/image"):
                raise ValueError("Word 结构图引用无效。")
            path = normpath(join("word", rel.get("Target", "")))
            if not path.startswith("word/media/") or path not in names:
                raise ValueError("Word 结构图缺失。")
            return archive.read(path)

        if _manifest(tree, read) != expected:
            raise ValueError("Word 正文、表格编号、图像内容或位置发生变化，已停止导出。")
