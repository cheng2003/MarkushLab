"""Shared Word typography for draft and variable tables."""
import re

from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor


WORD_FONT_SIZE = 12


def configure_draft_styles(doc):
    for name in ("Normal", "Title", "Heading 1", "Heading 2", "Footer"):
        style = doc.styles[name]
        style.font.name = "Times New Roman"
        style.font.size = Pt(WORD_FONT_SIZE)
        style.font.color.rgb = RGBColor(0, 0, 0)
        style.paragraph_format.line_spacing = 1.25
        fonts = style.element.get_or_add_rPr().rFonts
        for attribute in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme", "csTheme"):
            fonts.attrib.pop(qn(f"w:{attribute}"), None)
        fonts.set(qn("w:eastAsia"), "宋体")
        fonts.set(qn("w:cs"), "Times New Roman")
        for border in style.element.xpath("./w:pPr/w:pBdr"):
            border.getparent().remove(border)
    doc.styles["Normal"].paragraph_format.space_after = Pt(5)


def word_variable_pattern(names):
    labels = sorted({name for name in names if re.search(r"[0-9]", name)}, key=lambda name: (-len(name), name))
    if not labels:
        return None
    alternatives = "|".join(re.escape(label) for label in labels)
    return re.compile(rf"(?<![A-Za-z0-9_])(?:{alternatives})(?![A-Za-z0-9_])")


CARBON_RANGE_TOKEN = re.compile(r"(?<![A-Za-z0-9_])C(\d+)(?:([-–])(C?)(\d+))?(?![A-Za-z0-9_])")
BODY_VARIABLE_TOKEN = re.compile(r"(?<![A-Za-z0-9_])(?:R[1-9]\d*[a-z]?|X[1-9]\d*)(?![A-Za-z0-9_])")


def _add_formatted_runs(paragraph, text, *, bold=None):
    """Add text with standard chemical subscript formatting for carbon ranges (e.g. C1-C6 -> C₁-C₆)."""
    start = 0
    for match in CARBON_RANGE_TOKEN.finditer(text):
        if match.start() > start:
            paragraph.add_run(text[start:match.start()]).bold = bold
        paragraph.add_run("C").bold = bold
        sub1 = paragraph.add_run(match.group(1))
        sub1.bold = bold
        sub1.font.subscript = True
        if match.group(2) is not None:
            paragraph.add_run(match.group(2)).bold = bold
            if match.group(3):
                paragraph.add_run(match.group(3)).bold = bold
            sub2 = paragraph.add_run(match.group(4))
            sub2.bold = bold
            sub2.font.subscript = True
        start = match.end()
    if start < len(text):
        paragraph.add_run(text[start:]).bold = bold


def add_word_text(paragraph, text, variable_pattern=None, *, bold=None):
    if variable_pattern is None:
        _add_formatted_runs(paragraph, text, bold=bold)
        return
    start = 0
    for match in variable_pattern.finditer(text):
        if match.start() > start:
            _add_formatted_runs(paragraph, text[start:match.start()], bold=bold)
        token = match[0]
        parts = re.match(r"^([A-Za-z]+)([0-9]+[a-z]?)$", token)
        if parts:
            paragraph.add_run(parts.group(1)).bold = bold
            sup = paragraph.add_run(parts.group(2))
            sup.bold = bold
            sup.font.superscript = True
        else:
            for segment in re.split(r"([0-9]+)", token):
                if segment:
                    run = paragraph.add_run(segment)
                    run.bold = bold
                    if segment.isdigit():
                        run.font.superscript = True
        start = match.end()
    if start < len(text):
        _add_formatted_runs(paragraph, text[start:], bold=bold)


def draft_word_variables(draft, figures, body=()):
    body_vars = [
        token
        for block in body
        if isinstance(block, dict) and block.get("kind") == "text"
        for token in BODY_VARIABLE_TOKEN.findall(block.get("text") or "")
    ]
    return word_variable_pattern([
        *(site for reference in draft["structures"].values()
          for field in ("sites", "display_sites") for site in reference.get(field, ())),
        *(name for figure in figures for name in figure.get("sub_variables", ())),
        *body_vars,
    ])
