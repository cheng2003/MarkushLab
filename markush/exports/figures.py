"""Render chemical figures and place them in Word tables or inline definitions."""

from markush.export import resolve_hook
import io
from unicodedata import east_asian_width

from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt
from PIL import Image, ImageChops, ImageDraw, ImageFont
from rdkit import Chem
from rdkit.Chem.Draw import rdMolDraw2D

from .cdx_audit import DraftRenderingError, DrawingIntegrityError
from markush.claims.fragment_sources import claim_fragment_size_class as claim_fragment_size_class
from markush.chemistry import (
    atom_variable_count,
    draw_substituent,
    draw_variable_labels,
    fragment_endpoint_order,
    molecule,
    ring_label_boxes,
    ring_labels,
)
from markush.substituents.notation import fragment_sites
from .styles import WORD_FONT_SIZE, add_word_text


FRAGMENT_DRAWING_SIZES = {"medium": (1.42, 155), "large": (1.72, 189), "extra": (2.06, 223)}


def _draw_structure(drawer, mol, monochrome, x_sites, substituent):
    return _paint(drawer, mol, monochrome, x_sites, substituent)


def _paint(drawer, mol, monochrome, x_sites, substituent):
    options = drawer.drawOptions()
    if monochrome:
        options.useBWAtomPalette()
    if substituent:
        draw_substituent(drawer, mol)
    else:
        draw_variable_labels(mol, options, x_sites=x_sites)
        drawer.DrawMolecule(mol)
    drawer.FinishDrawing()
    return drawer.GetDrawingText()


def _ring_font(size):
    for filename in ("msyh.ttc", "simhei.ttf", "simsun.ttc", "NotoSansCJK-Regular.ttc", "PingFang.ttc"):
        try:
            font = ImageFont.truetype(filename, size=size)
        except OSError:
            continue
        if bytes(font.getmask("环")) != bytes(font.getmask("\uffff")):
            return font
    raise ValueError("缺少可显示中文变量名的字体，无法可靠导出结构图。")


def _draw_ring_labels(image, layout, names):
    canvas = ImageDraw.Draw(image)
    for _,name,_,(x0,y0,x1,y1) in ring_label_boxes(layout,names):
        font = _ring_font(max(1,round(min((x1-x0)/1.85, (y1-y0)*1.15))))
        box = canvas.textbbox((0,0), name, font=font)
        center = (x0+x1-box[0]-box[2])/2, (y0+y1-box[1]-box[3])/2
        canvas.rectangle((int(x0),int(y0),int(x1),int(y1)), fill="white")
        canvas.text(center, name, font=font, fill="black")


# One physical scale for a concrete fragment in both image and OLE runs.
# RDKit's default 1.5-unit bond becomes 66 pixels (15.84 pt at 300 dpi).
_FRAGMENT_SCALE = 44
_FRAGMENT_DPI = 300


def _fragment_canvas(mol):
    from markush.chemistry import prepare_substituent_depiction
    layout, _ = prepare_substituent_depiction(mol)
    coords = layout.GetConformer().GetPositions()
    spans = coords.max(axis=0) - coords.min(axis=0)
    size = tuple(int((span * _FRAGMENT_SCALE + 200) / 0.66) for span in spans[:2])
    if max(size) > 14000 or size[0] * size[1] > 18000000:
        raise DraftRenderingError("取代基尺寸过大，请单独导出结构并核对。")
    return size


class FragmentNeedsRow(DraftRenderingError):
    """Caller may retry in a full table row before adding the image or object."""


def fragment_inches(pixels, paragraph, height=None):
    # Table columns reserve space for the original numbers and counts.
    cell = paragraph._parent
    # Scale the complete figure, never crop a branch or split a molecule.
    natural = min(pixels / _FRAGMENT_DPI, 5.45)
    if height:
        natural = min(natural, 7.5 * pixels / height)
    if hasattr(cell, "_tc") and cell.width and natural > cell.width.inches - 0.22:
        raise FragmentNeedsRow("取代基过宽，需要在来源表中单独占一行。")
    return natural


def fragment_bond_points(points_per_pixel):
    return 1.5 * _FRAGMENT_SCALE * points_per_pixel


def _fixed_fragment(drawer):
    options = drawer.drawOptions()
    options.fixedBondLength = _FRAGMENT_SCALE
    options.fixedFontSize = 36
    options.bondLineWidth = 2.8


def render_structure_png(mol, width, height, *, monochrome=False, x_sites=0, substituent=False,
                         inline_fragment=False, legend="", atom_pixels=None):
    return _render_png(resolve_hook("_draw_structure", _draw_structure), mol, width, height, monochrome=monochrome, x_sites=x_sites,
                       substituent=substituent, inline_fragment=inline_fragment, legend=legend,
                       atom_pixels=atom_pixels)


def checked_png(render, mol, width, height, *, atom_pixels=None, **options):
    # Freeze a reference from the requested source before invoking Word's
    # replaceable drawing hook. Include cropping, labels and cut coordinates.
    positions = [] if atom_pixels is not None else None
    expected = _render_png(_paint, Chem.Mol(mol), width, height, atom_pixels=positions, **options)
    actual = render(Chem.Mol(mol), width, height, atom_pixels=atom_pixels, **options)
    if actual != expected or positions != atom_pixels:
        raise DrawingIntegrityError("Word 预览图与原始结构不一致，已停止导出。")
    return actual


def _render_png(paint, mol, width, height, *, monochrome, x_sites, substituent,
                inline_fragment, legend, atom_pixels):
    if inline_fragment:
        width, height = _fragment_canvas(mol)
    legend_lines = legend.splitlines()
    drawing_height = height - (10 + 24 * len(legend_lines)) if legend_lines else height
    drawer = rdMolDraw2D.MolDraw2DCairo(width, drawing_height)
    if inline_fragment:
        _fixed_fragment(drawer)
    raw = paint(drawer, mol, monochrome, x_sites, substituent)
    names = ring_labels(mol)
    if not (monochrome or legend or inline_fragment or names):
        return raw, width, height
    prepared = io.BytesIO()
    with Image.open(io.BytesIO(raw)) as source:
        image = source.convert("L") if monochrome or legend else source.copy()
        if names:
            reference = rdMolDraw2D.MolDraw2DSVG(width, drawing_height)
            if inline_fragment:
                _fixed_fragment(reference)
            layout = paint(reference, Chem.Mol(mol), monochrome, x_sites, substituent)
            for index in names:
                if (reference.GetDrawCoords(index) - drawer.GetDrawCoords(index)).Length() > 0.1:
                    raise ValueError("中文位点与图中连接位置不一致，已停止导出。")
            _draw_ring_labels(image, layout, names)
        if legend:
            combined = Image.new("L", (width, height), "white")
            combined.paste(image, (0, 0))
            caption = ImageDraw.Draw(combined)
            font = ImageFont.load_default(size=24)
            for index, line in enumerate(legend_lines):
                caption.text((width // 2, drawing_height + 16 + index * 24), line, anchor="mm", fill=0, font=font)
            image = combined
        if inline_fragment:
            bounds = ImageChops.invert(image.convert("L")).getbbox()
            if not bounds:
                raise DraftRenderingError("取代基未能绘制，已停止导出。")
            left, top, right, bottom = bounds
            if min(left, top, width-right, height-bottom) < 2:
                raise DraftRenderingError("取代基可能超出图像边界，已停止导出。")
            x0, y0 = max(0, left-10), max(0, top-10)
            image = image.crop((x0, y0, min(width, right+10), min(height, bottom+10)))
            if atom_pixels is not None:
                for index in range(mol.GetNumAtoms()):
                    point = drawer.GetDrawCoords(index)
                    atom_pixels.append((point.x-x0, point.y-y0))
        final_width, final_height = image.size
        image.save(prepared, format="PNG")
    return prepared.getvalue(), final_width, final_height


def add_structure_image(doc, mol, width, height, inches, *, monochrome=False, x_sites=0, substituent=False,
                        paragraph=None, legend="", description=""):
    inline_fragment = substituent and paragraph is not None
    raw, pixels, pixel_height = checked_png(
        render_structure_png, mol, width, height, monochrome=monochrome, x_sites=x_sites, substituent=substituent,
        inline_fragment=inline_fragment, legend=legend,
    )
    if inline_fragment:
        inches = fragment_inches(pixels, paragraph, pixel_height)
    picture = io.BytesIO(raw)
    if paragraph is None:
        paragraph = doc.add_paragraph()
        if monochrome:
            paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    shape = paragraph.add_run().add_picture(picture, width=Inches(inches))
    if description:
        shape._inline.docPr.set("descr", description)
    return paragraph


def structure_table(doc, columns):
    table = doc.add_table(rows=0, cols=columns)
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        border = OxmlElement(f"w:{edge}")
        border.set(qn("w:val"), "single")
        border.set(qn("w:sz"), "4")
        border.set(qn("w:color"), "D9D9D9")
        borders.append(border)
    table._tbl.tblPr.append(borders)
    return table


def label_inches(text):
    """Estimate column space at the document font size, including cell padding."""
    units = sum(1 if east_asian_width(c) in ("W", "F") else 0.6 for c in text)
    return units * WORD_FONT_SIZE / 72 + 0.24


def fit_header(table, widths):
    """Set both Word's grid and the already-created header cells before adding rows."""
    table.autofit = False
    for column, width in zip(table.columns, widths, strict=True):
        column.width = Inches(width)
        column.cells[0].width = Inches(width)


def add_table_row(table, *, keep_together=True):
    row = table.add_row()
    if keep_together:
        row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
    return row


def text_table(doc, headings, rows, widths, *, split_rows=False, compact=False, variable_columns=None):
    table = structure_table(doc, len(headings))
    table.autofit = False
    for column, width in zip(table.columns, widths):
        column.width = Inches(width)
    for index, values in enumerate((headings, *rows)):
        # Keep ordinary rows intact. A long assignment list may exceed a
        # printable page and needs Word's normal row splitting.
        long_row = any(len(value) > 420 * width for value, width in zip(values, widths))
        row = add_table_row(table, keep_together=not (split_rows and index > 0 and long_row))
        if index == 0:
            row._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
        for column, (cell, value, width) in enumerate(zip(row.cells, values, widths)):
            cell.width = Inches(width)
            paragraph = cell.paragraphs[0]
            formatting = paragraph.paragraph_format
            formatting.space_before = Pt(1 if compact else 2)
            formatting.space_after = Pt(2 if compact else 3)
            pattern = variable_columns.get(column) if variable_columns else None
            add_word_text(paragraph, value, pattern, bold=index == 0)


def add_fixed_structures(doc, groups, references, *, draw=add_structure_image):
    columns = min(2, len(groups))
    table = structure_table(doc, columns)
    for index, group in enumerate(groups):
        if index % columns == 0:
            row = add_table_row(table)
        cell = row.cells[index % columns]
        cell.paragraphs[0].add_run(references[group["name"]]["label"]).bold = True
        if mol := molecule(group["core"]):
            draw(cell, mol, 380, 180, 2.65, monochrome=True)
        else:
            raise DraftRenderingError("Word 正文的固定结构式有误，无法导出。")
    return table


def add_formula_figure(doc, label, group, width, *, draw=add_structure_image, strict=False):
    try:
        mol = molecule(group["core"])
        if mol is None:
            raise ValueError("结构式待核对。")
        if atom_variable_count(group) > 2:
            width = max(width, 5.2)
        picture = draw(doc, mol, 670, 300, width, monochrome=True, x_sites=atom_variable_count(group))
    except DrawingIntegrityError:
        raise
    except ValueError as exc:
        if strict:
            raise DraftRenderingError(f"Word 正文缺少{label}的通式图，无法导出。{exc}") from exc
        picture = doc.add_paragraph("结构式待核对。")
    picture.paragraph_format.keep_with_next = True
    caption = doc.add_paragraph(label)
    caption.alignment = WD_ALIGN_PARAGRAPH.CENTER
    caption.paragraph_format.keep_with_next = True
    return picture


def add_fragment_figures(doc, numbered, *, show_connection_marks=True, draw=add_structure_image):
    if not numbered:
        return
    lead = ("下列为限定中引用的片段。波浪线标出片段接回通式的位置。" if show_connection_marks
            else "下列片段结构式中的 R 编号标明与该通式连接的对应位置。")
    doc.add_paragraph(lead).paragraph_format.keep_with_next = True
    table = structure_table(doc, 2)
    for index, (name, smiles) in enumerate(numbered):
        if index % 2 == 0:
            row = add_table_row(table)
        cell = row.cells[index % 2]
        cell.paragraphs[0].add_run(name).bold = True
        if fragment := molecule(smiles):
            draw(cell, fragment, 420, 180, 2.65, monochrome=True, substituent=show_connection_marks)
            if show_connection_marks and len(sites := fragment_sites(smiles)) > 1:
                order = "、".join(f"R{site}" for site in fragment_endpoint_order(smiles))
                cell.add_paragraph(f"图中波浪线端自左至右依次连接 {order}。")
        else:
            cell.add_paragraph("片段结构待核对。")


def claim_fragment_size(fragment, size):
    if size == "compact":
        heavy_atoms = fragment.GetNumHeavyAtoms()
        inches = 0.92 if heavy_atoms <= 5 else 1.08
        drawing_height = round(84 + 3.6 * heavy_atoms)
    else:
        inches, drawing_height = FRAGMENT_DRAWING_SIZES[size]
    return inches, round(inches * 240), drawing_height


def add_claim_definition(doc, block, figures, draw, variable_pattern):
    paragraph = doc.add_paragraph()
    formatting = paragraph.paragraph_format
    role = block["role"]
    formatting.space_after = Pt(3 if role in {"summary-lead", "summary-item"} else 5)
    formatting.widow_control = True
    indent = 0.36 if role == "subchoice" else 0.20 if role in {"choice", "choice-heading"} else 0
    formatting.left_indent = Inches(indent)
    if role in {"claim", "intro", "summary-lead", "summary-item", "upper-limit", "limit", "plain"}:
        formatting.first_line_indent = Pt(WORD_FONT_SIZE * 2)
        if role not in {"summary-lead", "claim"}:
            formatting.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    parts = block.get("display_parts", [{"text": block["text"]}])
    if role in {"limit", "choice", "subchoice"}:
        formatting.keep_together = sum(len(p.get("structures", ())) for p in parts) <= 12
    for part in parts:
        if "text" in part:
            add_word_text(paragraph, part["text"], variable_pattern)
            continue
        for entry in part["structures"]:
            figure = figures[entry["label"]]
            fragment = molecule(figure["smiles"])
            if fragment is None:
                raise DraftRenderingError(f"Word 正文的{figure['label']}结构式有误，无法导出。")
            inches, width, height = claim_fragment_size(fragment, figure["size"])
            draw(doc, fragment, width, height, inches, monochrome=True, substituent=True,
                 paragraph=paragraph, description=figure["label"])
            if entry["separator"]:
                paragraph.add_run(entry["separator"])
    return paragraph
