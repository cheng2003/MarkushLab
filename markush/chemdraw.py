import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from threading import Lock
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from docx.enum.text import WD_ALIGN_PARAGRAPH
from rdkit import Chem
from rdkit.Chem import rdDepictor

from .chemistry import (FRAGMENT_CUT_FRACTION, atom_variable_positions, linked_scaffold_notes,
                        prepare_formula_layout, prepare_substituent_depiction, site_display_name,
                        substituent_variable_label)


PROG_ID = "ChemDraw.Document.6.0"
WORD_EXPORT_LOCK = Lock()


def cdxml(mol, *, x_sites=0, substituent=False, legend=""):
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
    coords = {node.get("id"): tuple(map(float, node.get("p").split())) for node in nodes}
    bonds = page.findall(".//b")
    next_id = max(int(element.get("id")) for element in document.iter() if element.get("id")) + 1
    new_points = []

    def point(parent, tag, x, y):
        nonlocal next_id
        element = ET.SubElement(parent, tag, id=str(next_id), p=f"{x:.2f} {y:.2f}")
        new_points.append(element)
        next_id += 1
        return element

    def label(text, x, y):
        ET.SubElement(point(page, "t", x, y), "s", font="3", size="10").text = text

    cut_indices = {index for _, index, _ in cuts}
    for atom in depiction.GetAtoms():
        if atom.GetAtomicNum() or not (site := atom.GetAtomMapNum()):
            continue
        index = atom.GetIdx()
        dummy = atom_nodes[index]
        dummy_id = dummy.get("id")
        x, y = coords[dummy_id]
        dummy.attrib.pop("Element", None)
        dummy.attrib.pop("Isotope", None)
        display = (substituent_variable_label(atom) or f"R{site}") if substituent else site_display_name(atom)
        if atom.GetDegree() != 1:
            label(display, x, y + 3)
            continue
        neighbor_id = atom_nodes[atom.GetNeighbors()[0].GetIdx()].get("id")
        nx, ny = coords[neighbor_id]
        dx, dy = x - nx, y - ny
        length = (dx * dx + dy * dy) ** 0.5 or 1
        ux, uy = dx / length, dy / length
        if index not in cut_indices:
            label(display, x + 2 * ux, y + 2 * uy + 3)
            continue
        bond = next(bond for bond in bonds if {bond.get("B"), bond.get("E")} == {dummy_id, neighbor_id})
        mark = ET.SubElement(page, "fragment", id=str(next_id))
        next_id += 1
        cx, cy = nx + FRAGMENT_CUT_FRACTION * dx, ny + FRAGMENT_CUT_FRACTION * dy
        half_width = length * 0.40
        start = point(mark, "n", cx + half_width * uy, cy - half_width * ux)
        end = point(mark, "n", cx - half_width * uy, cy + half_width * ux)
        ET.SubElement(mark, "b", id=str(next_id), B=start.get("id"), E=end.get("id"),
                      Display="Wavy", CrossingBonds=bond.get("id"))
        bond.set("CrossingBonds", str(next_id))
        next_id += 1
    for site, atom in atom_variable_positions(depiction, x_sites, drawing=True).items():
        x, y = coords[atom_nodes[atom.GetIdx()].get("id")]
        label(f"X{site}", x - 5, y + 3)
    if not substituent:
        for index, text in linked_scaffold_notes(depiction).items():
            x, y = coords[atom_nodes[index].get("id")]
            label(text, x - 5, y + 13)

    # RDKit may center structures at negative coordinates or use a sentinel for
    # a single atom. Move the complete drawing onto an ordinary positive page.
    legend_lines = legend.splitlines()
    if legend_lines:
        drawing_points = [tuple(map(float, node.get("p").split())) for node in nodes + new_points]
        left = min(x for x, _ in drawing_points)
        bottom = max(y for _, y in drawing_points)
        for index, line in enumerate(legend_lines):
            label(line, left, bottom + 19 + index * 13)
    points = nodes + new_points
    positions = [(0., 0.) if len(nodes) == 1 and not new_points else tuple(map(float, node.get("p").split()))
                 for node in points]
    left, top = (min(values) for values in zip(*positions))
    right, bottom = (max(values) for values in zip(*positions))
    right = max(right, left + max(map(len, legend_lines), default=0) * 5)
    for node, (x, y) in zip(points, positions, strict=True):
        node.set("p", f"{x - left + 24:.2f} {y - top + 24:.2f}")
    bounds = f"0 0 {right - left + 48:.2f} {bottom - top + 48:.2f}"
    page.set("BoundingBox", bounds)
    document.set("BoundingBox", bounds)
    return ET.tostring(document, encoding="utf-8", xml_declaration=True)


def word_available():
    if os.name != "nt" or not shutil.which("powershell.exe"):
        return False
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

    return all(registered(name) for name in ("Word.Application", "ChemDraw.Application", PROG_ID))


class EditableFigures:
    def __init__(self):
        self.files = []

    def draw(self, doc, mol, width, height, inches, *, monochrome=False, x_sites=0, substituent=False,
             paragraph=None, legend="", description=""):
        data = cdxml(mol, x_sites=x_sites, substituent=substituent, legend=legend)
        marker = f"{self.marker_prefix}{len(self.files) + 1:04d}__"
        self.files.append((marker, data, inches, inches * height / width))
        if paragraph is None:
            paragraph = doc.add_paragraph()
            paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        paragraph.add_run(marker)
        return paragraph

    def embed(self, template):
        if not self.files:
            raise ValueError("当前草稿没有可嵌入的结构图。")
        if not WORD_EXPORT_LOCK.acquire(blocking=False):
            raise ValueError("另一份 ChemDraw Word 正在生成，请稍后再试。")
        try:
            return self._embed(template)
        finally:
            WORD_EXPORT_LOCK.release()

    def _embed(self, template):
        if not word_available():
            raise ValueError("导出主机需要安装并注册 ChemDraw 和 Word。")
        worker = Path(__file__).resolve().parents[1] / "scripts" / "embed_chemdraw.ps1"
        with tempfile.TemporaryDirectory(prefix="markush-chemdraw-", ignore_cleanup_errors=True) as temporary:
            folder = Path(temporary).resolve()
            (folder / "draft.docx").write_bytes(template)
            manifest = []
            for index, (marker, data, width, height) in enumerate(self.files, 1):
                source = f"figure-{index}.cdxml"
                (folder / source).write_bytes(data)
                manifest.append({"marker": marker, "source": source, "width": width, "height": height})
            (folder / "figures.json").write_text(json.dumps(manifest), encoding="utf-8")
            try:
                converted = subprocess.run(["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive",
                                            "-File", str(worker), str(folder)], capture_output=True,
                                           timeout=min(300, 45 + len(self.files) * 4),
                                           creationflags=subprocess.CREATE_NO_WINDOW)
                if converted.returncode:
                    raise ValueError("ChemDraw Word 生成失败，请检查导出主机上的 Word 和 ChemDraw。")
                result = (folder / "editable.docx").read_bytes()
            except subprocess.TimeoutExpired as exc:
                raise ValueError("ChemDraw Word 生成超时，请检查导出主机或稍后再试。") from exc
            except OSError as exc:
                raise ValueError("无法读取 ChemDraw Word 的生成结果。") from exc
        verify_word(result, len(self.files))
        return result

    marker_prefix = "__MARKUSH_EDITABLE_FIGURE_"


def verify_word(data, figure_count):
    message = "导出的 Word 缺少可编辑 ChemDraw 对象。"
    try:
        with ZipFile(io.BytesIO(data)) as archive:
            body = archive.read("word/document.xml")
            objects = ET.fromstring(body).findall(".//{urn:schemas-microsoft-com:office:office}OLEObject")
            relationship_ns = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
            relations = {item.get("Id"): item.get("Target", "")
                         for item in ET.fromstring(archive.read("word/_rels/document.xml.rels"))
                         if item.get("Type", "").endswith("/oleObject") and item.get("TargetMode") != "External"}
            targets = [relations.get(item.get(relationship_ns + "id"), "") for item in objects]
            if (len(objects) != figure_count or len(set(targets)) != figure_count
                    or any(item.get("ProgID", "").casefold() != PROG_ID.casefold() or item.get("Type") != "Embed"
                           for item in objects)
                    or EditableFigures.marker_prefix.encode() in body):
                raise ValueError(message)
            for target in targets:
                if not target.startswith("embeddings/"):
                    raise ValueError(message)
                content = archive.read("word/" + target)
                if not content.startswith(bytes.fromhex("d0cf11e0a1b11ae1")) or b"VjCD0100" not in content:
                    raise ValueError(message)
    except (BadZipFile, ET.ParseError, KeyError) as exc:
        raise ValueError(message) from exc
