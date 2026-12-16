import io
import re
from collections import Counter, defaultdict
from itertools import groupby

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor
from PIL import Image, ImageChops, ImageDraw, ImageFont
from rdkit import Chem
from rdkit.Chem.Draw import rdMolDraw2D

from .chemistry import (DIRECT_BONDS, LINKED_R_VALUE, atom_variable_count, core_site_labels, direct_bond_type,
                        draw_substituent, draw_variable_labels, ring_label_boxes, ring_labels,
                        fragment_endpoint_order, is_atom_variable, labels, linked_r_layout, linked_r_outer_bonds, molecule,
                        split_linked_r_values, validate_linked_r_values)
from .fragment_split import prune_group_sub_definitions, sub_definition_option_matches
from .stage1_names import naming_issues
from .linked_r_batch import chain_sites, linked_r_chain, linked_r_graph
from .partial_evidence import read_partial_evidence
from .stage1_clause import ApplicabilityLimit, clause_limits, inherited_restrictions, vacancy_requirements
from .stage1_subdefinition import read_manual_definitions
from .stage1_word import WordCheck
from .stage1_text import (APPLICABILITY_INTRO, CHOICE_INTRO, COMBINATION_LIMIT_INTRO, PAIR_CONNECTIONS,
                          SHARED_SUFFIX, VACANCY_RULE, audit_formula_text, read_combination_limits,
                          read_site_terms, read_vacancy_rules, rendered_digest)
from .upper_layering import option_values
from .work import groups_for_claim


SUBSTITUENT_NAMES = {
    "[*]": "不存在",
    "[H][*]": "氢", "[*][H]": "氢", "F[*]": "氟", "[*]F": "氟",
    "Cl[*]": "氯", "[*]Cl": "氯", "Br[*]": "溴", "[*]Br": "溴", "I[*]": "碘", "[*]I": "碘",
    "C[*]": "甲基", "[*]C": "甲基", "CC[*]": "乙基", "[*]CC": "乙基",
    "O[*]": "羟基", "[*]O": "羟基", "CO[*]": "甲氧基", "[*]OC": "甲氧基",
    "CCO[*]": "乙氧基", "[*]OCC": "乙氧基", "FC(F)(F)[*]": "三氟甲基", "[*]C(F)(F)F": "三氟甲基",
}

# Canonical RDKit-normalized short acyclic substituents written directly in Chinese patent prose.
# Ring-containing groups, chiral/E-Z fragments, and charged/isotopic groups stay as drawn figures.
_SHORT_ACYCLIC_TEMPLATES = (
    # Halogens
    ("F[*]", "氟"),
    ("Cl[*]", "氯"),
    ("Br[*]", "溴"),
    ("I[*]", "碘"),
    # C1-C4 acyclic alkyl
    ("C[*]", "甲基"),
    ("CC[*]", "乙基"),
    ("CCC[*]", "正丙基"),
    ("CC(C)[*]", "异丙基"),
    ("CCCC[*]", "正丁基"),
    ("CC(C)C[*]", "异丁基"),
    ("CCC(C)[*]", "仲丁基"),
    ("CC(C)(C)[*]", "叔丁基"),
    # Short unsaturated acyclic
    ("C=C[*]", "乙烯基"),
    ("C#C[*]", "乙炔基"),
    ("C=CC[*]", "烯丙基"),
    # Haloalkyl
    ("FC[*]", "氟甲基"),
    ("FC(F)[*]", "二氟甲基"),
    ("FC(F)(F)[*]", "三氟甲基"),
    ("ClC(Cl)(Cl)[*]", "三氯甲基"),
    ("FC(F)(F)C[*]", "2,2,2-三氟乙基"),
    # Oxygen groups
    ("O[*]", "羟基"),
    ("CO[*]", "甲氧基"),
    ("CCO[*]", "乙氧基"),
    ("CCCO[*]", "正丙氧基"),
    ("CC(C)O[*]", "异丙氧基"),
    ("CC(C)(C)O[*]", "叔丁氧基"),
    ("FC(F)O[*]", "二氟甲氧基"),
    ("FC(F)(F)O[*]", "三氟甲氧基"),
    ("OC[*]", "羟甲基"),
    ("OCC[*]", "2-羟乙基"),
    # Nitrogen groups
    ("N[*]", "氨基"),
    ("CN[*]", "甲氨基"),
    ("CN(C)[*]", "二甲氨基"),
    ("CCN[*]", "乙氨基"),
    ("CCN(CC)[*]", "二乙氨基"),
    ("N#C[*]", "氰基"),
    # Carbonyl / carboxyl / ester / amide
    ("O=C[*]", "甲酰基"),
    ("CC(=O)[*]", "乙酰基"),
    ("O=C(O)[*]", "羧基"),
    ("COC(=O)[*]", "甲氧羰基"),
    ("CCOC(=O)[*]", "乙氧羰基"),
    ("NC(=O)[*]", "氨甲酰基"),
    ("CNC(=O)[*]", "N-甲基氨甲酰基"),
    ("CN(C)C(=O)[*]", "N,N-二甲基氨甲酰基"),
    ("CC(=O)N[*]", "乙酰氨基"),
    # Sulfur groups
    ("S[*]", "巯基"),
    ("CS[*]", "甲硫基"),
    ("CCS[*]", "乙硫基"),
    ("CS(=O)[*]", "甲亚磺酰基"),
    ("CS(=O)(=O)[*]", "甲磺酰基"),
    ("NS(=O)(=O)[*]", "氨磺酰基"),
)

_SHORT_SYMMETRIC_DIVALENT_TEMPLATES = (
    ("[*]C[*]", "亚甲基"),
    ("[*]CC[*]", "亚乙基"),
    ("[*]CCC[*]", "亚丙基"),
    ("[*]CCCC[*]", "亚丁基"),
    ("[*]CCCCC[*]", "亚戊基"),
    ("[*]CCCCCC[*]", "亚己基"),
    ("[*]O[*]", "-O-"),
    ("[*]S[*]", "-S-"),
    ("[*]N[*]", "-NH-"),
    ("[*]C(=O)[*]", "-C(=O)-"),
    ("[*]S(=O)(=O)[*]", "-SO₂-"),
)


def _canonical_fragment_key(smiles, *, attachments=1, allow_nitro=False):
    mol = molecule(smiles)
    if mol is None or mol.GetRingInfo().NumRings() > 0:
        return None
    dummies = [atom for atom in mol.GetAtoms() if atom.GetAtomicNum() == 0]
    if len(dummies) != attachments:
        return None
    if any(dummy.GetDegree() != 1 or dummy.GetBonds()[0].GetBondType() != Chem.BondType.SINGLE for dummy in dummies):
        return None
    for atom in mol.GetAtoms():
        if atom.GetNumRadicalElectrons() or atom.GetIsotope():
            return None
        if atom.GetFormalCharge() and not allow_nitro:
            return None
        if atom.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED:
            return None
    for bond in mol.GetBonds():
        if bond.GetStereo() != Chem.BondStereo.STEREONONE:
            return None
    cleaned = Chem.Mol(mol)
    for atom in cleaned.GetAtoms():
        if atom.GetAtomicNum() == 0:
            atom.SetAtomMapNum(0)
            atom.SetIsotope(0)
            if atom.HasProp("atomLabel"):
                atom.ClearProp("atomLabel")
    return Chem.MolToSmiles(cleaned, isomericSmiles=True, canonical=True)


SHORT_ACYCLIC_NAMES = {
    _canonical_fragment_key(template, attachments=1): name
    for template, name in _SHORT_ACYCLIC_TEMPLATES
}
SHORT_ACYCLIC_NAMES[_canonical_fragment_key("O=[N+]([O-])[*]", attachments=1, allow_nitro=True)] = "硝基"
SHORT_ACYCLIC_NAMES.pop(None, None)

SHORT_DIVALENT_NAMES = {
    _canonical_fragment_key(template, attachments=2): name
    for template, name in _SHORT_SYMMETRIC_DIVALENT_TEMPLATES
}
SHORT_DIVALENT_NAMES.pop(None, None)


def short_substituent_name(smiles):
    """Return standard Chinese name for a short acyclic monovalent substituent, else None."""
    key = _canonical_fragment_key(smiles, attachments=1)
    if key is not None:
        return SHORT_ACYCLIC_NAMES.get(key)
    nitro_key = _canonical_fragment_key(smiles, attachments=1, allow_nitro=True)
    return SHORT_ACYCLIC_NAMES.get(nitro_key) if nitro_key is not None else None


def short_divalent_name(smiles):
    """Return standard Chinese name for a symmetric short acyclic divalent linker, else None."""
    key = _canonical_fragment_key(smiles, attachments=2)
    return SHORT_DIVALENT_NAMES.get(key) if key is not None else None

FRAGMENT_REFERENCE = re.compile(r"片段 A[1-9]\d*(?:[、或]片段 A[1-9]\d*)*")
FRAGMENT_DRAWING_SIZES = {"medium": (1.42, 155), "large": (1.72, 189), "extra": (2.06, 223)}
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


class DraftRenderingError(ValueError):
    pass


def claim_display_parts(text, figures):
    """Resolve structural alternatives beside the words that define them."""
    parts = []
    start = 0
    for match in FRAGMENT_REFERENCE.finditer(text):
        terms = re.split(r"([、或])", match[0])
        if any(name not in figures for name in terms[::2]):
            continue
        if match.start() > start:
            parts.append({"text": text[start:match.start()]})
        end = match.end()
        punctuation = text[end:end+1]
        trailing = punctuation if len(terms) > 3 and punctuation in {"，", "。"} else ""
        parts.append({"structures": [
            {"label": name, "separator": terms[index + 1] if index + 1 < len(terms) else trailing}
            for index, name in enumerate(terms) if index % 2 == 0
        ], "multiline": len(terms) > 3})
        start = end + len(trailing)
    if parts and start < len(text):
        parts.append({"text": text[start:]})
    return parts


def structure_references(groups):
    formula_index = fixed_index = 0
    references = {}
    for group in groups:
        sites = sorted(set(map(int, re.findall(r"\[(?:\d+)?\*:(\d+)\]", group["core"]))))
        site_names = core_site_labels(group["core"])
        atom_sites = [f"X{site}" for site in range(1, atom_variable_count(group) + 1)]
        if sites or atom_sites:
            formula_index += 1
            references[group["name"]] = {
                "label": f"式（I-{formula_index}）", "kind": "formula",
                "sites": atom_sites + [f"R{site}" for site in sites],
                "display_sites": atom_sites + [site_names.get(site, f"R{site}") for site in sites],
                "site_labels": {str(site): site_names.get(site, f"R{site}") for site in sites},
            }
        else:
            fixed_index += 1
            references[group["name"]] = {"label": f"化合物（F{fixed_index}）", "kind": "fixed"}
    return references


def claim_content(rules, claim):
    text = f"根据权利要求 {claim['parent']} 所述的化合物" if claim.get("parent") else "一种具有下列通式之一的化合物"
    groups = groups_for_claim(rules, claim)
    return {"id": claim["id"], "lead": text, "title": claim.get("title", ""),
            "groups": [group["name"] for group in groups], "text": claim.get("text", "")}


def stage1_draft(rules):
    structures = structure_references(rules["groups"])
    numbers = {claim["id"]: number for number, claim in enumerate(rules["claims"], 1)}
    claims = []
    for claim in rules["claims"]:
        number = numbers[claim["id"]]
        parent = numbers.get(claim.get("parent"))
        subject = f"根据权利要求{parent}所述的化合物" if parent else "一种化合物"
        formulas = []
        fixed = []
        for group in groups_for_claim(rules, claim):
            name = group["name"]
            combos = allowed_combinations(group)
            if structures[name]["kind"] == "formula" and combos:
                formulas.append(name)
            elif structures[name]["kind"] == "fixed" and any(not combo for combo in combos):
                fixed.append(name)
        claims.append({"number": number, "subject": subject, "formulas": formulas, "fixed": fixed,
                       "title": claim.get("title", ""), "text": claim.get("text", ""),
                       "restricted": bool(claim.get("combinations"))})
    return {"structures": structures, "claims": claims}


def allowed_combinations(group):
    return group["combinations"] if group["combinations"] is not None else group["assignments"].values()


def _draw_structure(drawer, mol, monochrome, x_sites, substituent):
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


def render_structure_png(mol, width, height, *, monochrome=False, x_sites=0, substituent=False,
                         inline_fragment=False, legend=""):
    legend_lines = legend.splitlines()
    drawing_height = height - (10 + 24 * len(legend_lines)) if legend_lines else height
    drawer = rdMolDraw2D.MolDraw2DCairo(width, drawing_height)
    raw = _draw_structure(drawer, mol, monochrome, x_sites, substituent)
    names = ring_labels(mol)
    if not (monochrome or legend or inline_fragment or names):
        return raw, width, height
    prepared = io.BytesIO()
    with Image.open(io.BytesIO(raw)) as source:
        image = source.convert("L") if monochrome or legend else source.copy()
        if names:
            reference = rdMolDraw2D.MolDraw2DSVG(width, drawing_height)
            layout = _draw_structure(reference, Chem.Mol(mol), monochrome, x_sites, substituent)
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
            if bounds:
                _, top, _, bottom = bounds
                image = image.crop((0, max(0, top - 5), width, min(height, bottom + 5)))
        final_width, final_height = image.size
        image.save(prepared, format="PNG")
    return prepared.getvalue(), final_width, final_height


def add_structure_image(doc, mol, width, height, inches, *, monochrome=False, x_sites=0, substituent=False,
                        paragraph=None, legend="", description=""):
    inline_fragment = substituent and paragraph is not None
    raw, _, _ = render_structure_png(
        mol, width, height, monochrome=monochrome, x_sites=x_sites, substituent=substituent,
        inline_fragment=inline_fragment, legend=legend,
    )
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


def fragment_definitions(combinations, fragment_labels=None):
    fragments = {}
    numbered = []
    used = set()
    for smiles in dict.fromkeys(part for combo in combinations for part in combo if not is_atom_variable(part)):
        sites = fragment_sites(smiles)
        name = SUBSTITUENT_NAMES.get(re.sub(r"\[\*:\d+\]", "[*]", smiles))
        if not name and len(sites) == 1:
            name = short_substituent_name(smiles)
        if not name or (sites, name) in used or (fragment_labels is not None and smiles in fragment_labels):
            if fragment_labels is None:
                name = f"片段 A{len(numbered)+1}"
            else:
                name = fragment_labels.setdefault(smiles, f"片段 A{len(fragment_labels)+1}")
            numbered.append((name, smiles))
        used.add((sites, name))
        fragments[smiles] = (sites, name)
    return fragments, numbered


def fragment_sites(smiles):
    return tuple(sorted({int(site) for site in re.findall(r"\[(?:\d+)?\*:(\d+)\]", smiles)}))


def restriction_sentence(group, parent_group, parent_number, fragments):
    """Write a dependent claim in per-site language when it is exactly a per-site filter of its parent."""
    if parent_group is None or group.get("atom_choices") or atom_variable_count(group):
        return None
    child = {tuple(sorted(combo)) for combo in allowed_combinations(group)}
    parent = {tuple(sorted(combo)) for combo in allowed_combinations(parent_group)}
    if not child or not child < parent:
        return None
    values, order, parent_values = {}, {}, {}
    for combo in parent:
        for part in combo:
            sites = fragment_sites(part)
            if len(sites) == 1:
                parent_values.setdefault(sites[0], set()).add(part)
    for combo in child:
        for part in combo:
            sites = fragment_sites(part)
            if len(sites) != 1:
                return None
            values.setdefault(sites[0], set()).add(part)
            order.setdefault(sites[0], [])
            if part not in order[sites[0]]:
                order[sites[0]].append(part)
    filtered = set()
    for combo in parent:
        keep = True
        for site, parts in values.items():
            found = [part for part in combo if fragment_sites(part) == (site,)]
            if len(found) != 1 or found[0] not in parts:
                keep = False
                break
        if keep:
            filtered.add(combo)
    if filtered != child:
        return None
    terms = []
    for site in sorted(values):
        if values[site] == parent_values.get(site):
            continue
        parts = sorted(values[site], key=order[site].index)
        labels = [fragments[part][1] for part in parts]
        if len(labels) == 1:
            terms.append(f"R{site}为{labels[0]}")
        else:
            terms.append(f"R{site}选自" + "、".join(labels))
    if not terms:
        return None
    return "其中，" + "，".join(terms) + f"，其余限定沿用权利要求 {parent_number}。"


def combination_definition(combo, fragments):
    terms = []
    for sites, name in sorted(fragments[part] for part in combo if not is_atom_variable(part)):
        if len(sites) == 1:
            terms.append(f"R{sites[0]}不存在" if name == "不存在" else f"R{sites[0]}为{name}")
        elif sites:
            positions = "、".join(f"R{site}" for site in sites)
            terms.append(f"{positions}由{name}共同连接")
        else:
            terms.append(f"{name}的连接位置待核对")
    return "，".join(terms) + "。" if terms else "取代基限定待核对。"


def add_formula_figure(doc, label, group, width, *, draw=add_structure_image, strict=False):
    try:
        mol = molecule(group["core"])
        if mol is None:
            raise ValueError("结构式待核对。")
        if atom_variable_count(group) > 2:
            width = max(width, 5.2)
        picture = draw(doc, mol, 670, 300, width, monochrome=True, x_sites=atom_variable_count(group))
    except ValueError as exc:
        if strict:
            raise DraftRenderingError(f"Word 正文缺少{label}的通式图，无法导出。{exc}") from exc
        picture = doc.add_paragraph("结构式待核对。")
    picture.paragraph_format.keep_with_next = True
    caption = doc.add_paragraph(label)
    caption.alignment = WD_ALIGN_PARAGRAPH.CENTER
    caption.paragraph_format.keep_with_next = True
    return picture


def add_fragment_figures(doc, numbered, *, show_connection_marks=False, draw=add_structure_image):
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


def add_formula_definition(doc, reference, group, *, draw=True, limit=1000, fragment_labels=None, width=4.7,
                           parent_group=None, parent_number=None):
    x_sites = atom_variable_count(group)
    atom_labels = [f"X{site}" for site in range(1, x_sites + 1)]
    if draw:
        add_formula_figure(doc, reference["label"], group, width)
    combinations = list(dict.fromkeys(tuple(sorted(combo)) for combo in allowed_combinations(group)))
    shown = combinations[:limit]
    fragments, numbered = fragment_definitions(shown, fragment_labels)
    if parent_group is not None and parent_number is not None:
        sentence = restriction_sentence(group, parent_group, parent_number, fragments)
        if sentence:
            doc.add_paragraph(sentence).paragraph_format.keep_with_next = True
            add_fragment_figures(doc, numbered)
            return fragments
    sites = "、".join(reference["sites"])
    if x_sites:
        positions = "、".join(atom_labels)
        meaning = ("C、N、O、S分别表示碳、氮、氧、硫原子，氢数按同组连接和价态确定。不存在的R位不引入额外原子。"
                   if group.get("atom_choices") else "CH 表示带一个氢的碳，N 表示不带氢的氮。")
        lead = (f"{positions}标在对应的原子位置。{meaning}"
                f"{sites}按下表同一行取值，各行之间不可交叉组合。")
    else:
        lead = (f"其中，{sites}的取值组合为下表任一行所列的一组。"
                if len(reference["sites"]) > 1 else f"其中，{sites}为下表任一行所列的取代基。")
    doc.add_paragraph(lead).paragraph_format.keep_with_next = True
    if len(combinations) > len(shown):
        doc.add_paragraph(f"本稿仅展示前 {len(shown):,} 组，共 {len(combinations)} 组，完整限定待补入。")
    if x_sites:
        assignments = {}
        for number, combo in group["assignments"].items():
            assignments.setdefault(tuple(sorted(combo)), []).append(number)
        rows = []
        for index, combo in enumerate(shown, 1):
            atom_values = defaultdict(list)
            for part in combo:
                if is_atom_variable(part):
                    position, value = part.split("=", 1)
                    atom_values[position].append(value)
            values = ["、".join(atom_values[label]) or "待核对" for label in atom_labels]
            substituents = [part for part in combo if not is_atom_variable(part)]
            rows.append((str(index), *values,
                         combination_definition(substituents, fragments) if substituents else "—",
                         "、".join(assignments.get(combo, [])) or "—"))
        atom_width = min(0.50, 2.5 / x_sites)
        text_table(doc, ("组合", *atom_labels, "取代基限定", "输入编号"), rows,
                   (0.58, *([atom_width] * x_sites), 4.52 - atom_width * x_sites, 0.90))
    else:
        text_table(doc, ("组合", "取代基限定"),
                   [(str(index), combination_definition(combo, fragments)) for index, combo in enumerate(shown, 1)],
                   (0.65, 5.35))
    add_fragment_figures(doc, numbered)
    return fragments


def factor_stage1_combinations(combinations, fragments, directions):
    """Merge alternatives at one position only when every other choice matches."""
    positions = {}
    for part in dict.fromkeys(part for combo in combinations for part in combo):
        if is_atom_variable(part):
            positions[part] = ("X", int(part[1:part.index("=")]))
        else:
            positions[part] = ("R", *fragments[part][0])
    partitions = defaultdict(list)
    for combo in combinations:
        ordered = sorted(combo, key=lambda part: (positions[part][0] != "X", positions[part][1:]))
        sites = tuple(positions[part] for part in ordered)
        orientation = tuple(directions.get(part, ()) for part in ordered)
        partitions[sites, orientation].append(tuple(frozenset((part,)) for part in ordered))

    for (sites, _), clauses in partitions.items():
        # Prefer grouping changes at the later sites before trying the earlier sites.
        for index in reversed(range(len(sites))):
            matched = defaultdict(set)
            for clause in clauses:
                matched[clause[:index] + clause[index + 1:]].update(clause[index])
            clauses = [shared[:index] + (frozenset(values),) + shared[index:]
                       for shared, values in matched.items()]
        yield from ((sites, clause) for clause in clauses)


def stage1_term(position, parts, fragments, directions):
    kind, *sites = position
    if kind == "X":
        values = "或".join(dict.fromkeys(part.split("=", 1)[1] for part in parts))
        return f"X{sites[0]}为{values}"
    names = list(dict.fromkeys(fragments[part][1] for part in parts))
    if not sites:
        return f"{'、'.join(names)}的连接位置待核对"
    options = "、".join(names[:-1]) + "或" + names[-1] if len(names) > 1 else names[0]
    label = "、".join(f"R{site}" for site in sites)
    if len(sites) > 2:
        order = "、".join(f"R{site}" for site in directions[parts[0]])
        return f"{label}由{options}共同连接（图中波浪线端自左至右依次连接 {order}）"
    if len(sites) > 1:
        return f"{label}由{options}共同连接"
    if names == ["不存在"]:
        return f"{label}不存在"
    return f"{label}{'选自' if len(names) > 1 else '为'}{options}"


def _unknown_references(group, reference):
    # The join numbers inside a linked fragment are local ports, not variables.
    sites = set()
    for combo in allowed_combinations(group):
        for term in combo:
            if is_atom_variable(term) or LINKED_R_VALUE.fullmatch(term):
                sites.add(term.split("=", 1)[0])
            else:
                sites.update(f"R{i}" for i in fragment_sites(term))
    return sorted(sites.difference(reference["sites"]), key=lambda name: (name[0], int(name[1:])))


def stage1_formula_content(group, fragment_labels):
    combinations = list(dict.fromkeys(tuple(sorted(combo)) for combo in allowed_combinations(group)))
    fragments, _ = fragment_definitions(combinations, fragment_labels)
    directions = {part: fragment_endpoint_order(part) for part, (sites, _) in fragments.items() if len(sites) > 2}
    option_order = {part: index for index, part in enumerate(dict.fromkeys(
        part for combo in combinations for part in combo))}
    clauses = list(factor_stage1_combinations(combinations, fragments, directions))
    paragraphs = []
    if any(len(sites) == 2 for sites, _ in fragments.values()):
        paragraphs.append({"text": PAIR_CONNECTIONS, "role": "notation"})
    if len(clauses) > 1:
        paragraphs.append({"text": CHOICE_INTRO, "role": "intro"})

    index = 1
    for positions, rows in groupby(clauses, key=lambda row: row[0]):
        terms = [[stage1_term(position, sorted(parts, key=option_order.__getitem__), fragments, directions)
                  for position, parts in zip(positions, choices)] for _, choices in rows]
        shared = {i for i, column in enumerate(zip(*terms)) if len(set(column)) == 1}
        if len(terms) > 1 and 0 < len(shared) < len(positions):
            heading = "，".join(text for i, text in enumerate(terms[0]) if i in shared)
            children = ["，".join(text for i, text in enumerate(row) if i not in shared) for row in terms]
            # Keep the flat form when sharing text would make the draft longer.
            if (len(heading + SHARED_SUFFIX) + sum(len(text) + 1 for text in children)
                    < sum(len("，".join(row)) for row in terms)):
                paragraphs.append({"text": f"{index}）{heading}{SHARED_SUFFIX}", "role": "choice-heading"})
                paragraphs.extend({"text": f"（{child}）{text}。", "role": "subchoice"}
                                  for child, text in enumerate(children, 1))
                index += 1
                continue
        for row in terms:
            prefix = f"{index}）" if len(clauses) > 1 else "其中，"
            paragraphs.append({"text": prefix + ("，".join(row) or "变量取值待核对") + "。",
                               "role": "choice" if len(clauses) > 1 else "limit"})
            index += 1
    return fragments, combinations, paragraphs


def _linked_figure_order(smiles, ports, extra_sites, names):
    """Translate internal joins into the destinations visible on this formula."""
    multiple_anchors = sum(port["atom_index"] is not None for port in ports) > 1
    destinations = {number: names.get(number, f"R{number}") for number in extra_sites}
    for port in ports:
        target = port["target"]
        if multiple_anchors and port["atom_index"] is not None:
            target = f"骨架端点 {port['port']}"
        elif target.startswith("R") and target[1:].isdigit():
            target = names.get(int(target[1:]), target)
        destinations[port["port"]] = target
    order = fragment_endpoint_order(smiles)
    if len(order) != len(destinations) or set(order) != destinations.keys():
        raise ValueError("片段图的波浪线端点与通式不一致。")
    return tuple(destinations[port] for port in order)


def _direction_note(order):
    if len(order) == 1:
        return f"（波浪线端连接{order[0]}）"
    return "（图中波浪线端自左至右依次连接" + "、".join(order) + "）"


def combination_limit_content(combinations, core, layout, fragment_labels, linked_figures, *, local=False):
    """Return the written conditions and vocabulary for the separate reader."""
    if core is None or not combinations:
        raise ValueError("缺少可写入组合限定的通式或取值。")
    sites = core_site_labels(core)
    outer = linked_r_outer_bonds(core, layout)
    fragments, terms, directions = {}, {}, {}
    options = defaultdict(dict)
    order = {part: index for index, part in enumerate(dict.fromkeys(part for row in combinations for part in row))}
    for part in order:
        if is_atom_variable(part):
            position, value = part.split("=", 1)
            label = position
        else:
            linked = LINKED_R_VALUE.fullmatch(part)
            smiles = linked[2] if linked else part
            fragment = molecule(smiles)
            if fragment is None:
                raise ValueError("组合限定的取代基无法解析。")
            marks = fragment_sites(smiles)
            external = tuple(number for number in marks if number in outer)
            numbers = tuple(sorted((int(linked[1][1:]), *external))) if linked else marks
            if not numbers:
                raise ValueError("组合限定缺少取代基的连接位置。")
            variable_names = "、".join(sites.get(number, f"R{number}") for number in numbers)
            label = variable_names if len(numbers) == 1 else f"连接{variable_names}的基团"

            value = fragment_labels.get(smiles)
            if value is None and linked and not external:
                if (fragment.GetNumAtoms() == 2 and any(atom.GetAtomicNum() == 1 and not atom.GetIsotope()
                                                       for atom in fragment.GetAtoms())):
                    value = "H"
                elif (direct := direct_bond_type(fragment)) is not None:
                    value = DIRECT_BONDS[direct]
                elif len(layout.get(linked[1], ())) == 2:
                    value = short_divalent_name(smiles)
            if value is None and len(numbers) == 1:
                simple = SUBSTITUENT_NAMES.get(re.sub(r"\[\*:\d+\]", "[*]", smiles))
                value = {"氢": "H", "不存在": "无取代基"}.get(simple, simple) or short_substituent_name(smiles)
            if value is None or (value in options[label] and options[label][value] != part):
                value = fragment_labels.setdefault(smiles, f"片段 A{len(fragment_labels)+1}")
            fragments[part] = (numbers, value)
            if value.startswith("片段 A"):
                if linked:
                    linked_figures.add(smiles)
                    endpoints = _linked_figure_order(smiles, layout[linked[1]], external, sites)
                else:
                    endpoints = tuple(sites.get(n, f"R{n}") for n in fragment_endpoint_order(smiles))
                if len(endpoints) > 1:
                    directions[part] = endpoints
        if value in options[label] and options[label][value] != part:
            raise ValueError(f"{label} 的组合限定存在同名取值。")
        options[label][value] = part
        terms[part] = (label, value)

    paragraphs = [{"text": APPLICABILITY_INTRO if local else COMBINATION_LIMIT_INTRO, "role": "intro"}]
    for index, (_, choices) in enumerate(factor_stage1_combinations(combinations, fragments, directions), 1):
        conditions = []
        for row in choices:
            parts = sorted(row, key=order.__getitem__)
            label = terms[parts[0]][0]
            values = [terms[part][1] for part in parts]
            # Only alternatives with the same visible destinations are factored together.
            # Opposite atom maps can produce identical PNGs, so the order must be printed.
            suffix = _direction_note(directions[parts[0]]) if parts[0] in directions else ""
            conditions.append(f"{label}{'选自' if len(values) > 1 else '为'}{'或'.join(values)}{suffix}")
        paragraphs.append({"text": f"{index}）{'，'.join(conditions)}。", "role": "choice"})
    return paragraphs, options


def upper_definition_paragraphs(definition, labels, *, site_names=None):
    position = (site_names or {}).get(definition["site"], f"R{definition['site']}")
    variables = definition.get("variables", [position + "a"])
    start = f"在一些实施方案中，{position}选自"
    figure = definition["figure"]
    term = labels.setdefault(figure, f"片段 A{len(labels)+1}")
    text_frags = {}

    def resolve_value(value):
        if value is None:
            return "H"
        if not value.strip():
            return "待核对"
        if short := short_substituent_name(value):
            text_frags[short] = {"label": short, "smiles": value, "sites": list(fragment_sites(value))}
            return short
        return labels.setdefault(value, f"片段 A{len(labels)+1}")

    terms = [[resolve_value(value) for value in option_values(option)] for option in definition["options"]]

    def sort_choices(raw_choices):
        return sorted(
            dict.fromkeys(raw_choices),
            key=lambda item: (0 if item == "H" else 1 if not item.startswith("片段 A") else 2),
        )

    def format_choices(variable, raw_choices):
        choices = sort_choices(raw_choices)
        if len(choices) == 1:
            return f"{variable}为{choices[0]}"
        return f"{variable}选自" + "、".join(choices[:-1]) + "或" + choices[-1]

    def attach_text_frags(paragraph, names_used):
        matched = {name: dict(text_frags[name]) for name in names_used if name in text_frags}
        if matched:
            paragraph["text_fragments"] = matched
        return paragraph

    out = []
    if maximum := definition.get("category_max"):
        low = definition.get("category", {}).get("min_carbons", 1)
        carbons = f"C{low}–C{maximum}" if maximum > low else f"C{maximum}"
        out.append({"text": f"{start}{carbons} {definition['category']['name']}，"
                            f"所述基团任选被一个下文所列的 {variables[0]} 取代。", "role": "limit"})

    if definition.get("source") == "manual" and definition.get("display_mode") == "paired":
        out.append({"text": f"{start}{term}，其中子变量符合下列任一组取值。", "role": "limit"})
        for index, row in enumerate(dict.fromkeys(tuple(row) for row in terms), 1):
            choices = "，".join(f"{name}为{value}" for name, value in zip(variables, row, strict=True))
            out.append(attach_text_frags({"text": f"{index}）{choices}。", "role": "limit"}, row))
        return out

    if definition.get("source") == "manual" and definition.get("display_mode") == "independent":
        out.append({"text": f"{start}{term}。", "role": "limit"})
        for index, variable in enumerate(variables):
            col = [row[index] for row in terms]
            out.append(attach_text_frags(
                {"text": f"在一些实施方案中，{format_choices(variable, col)}。", "role": "limit"},
                col,
            ))
        return out

    if len(variables) == 1:
        choices = sort_choices(row[0] for row in terms)
        if len(choices) == 1:
            limit = f"{variables[0]} 为{choices[0]}"
        else:
            limit = f"{variables[0]} 选自" + "、".join(choices[:-1]) + "或" + choices[-1]
    else:
        columns = [sort_choices(row[index] for row in terms) for index in range(len(variables))]
        if all(col == columns[0] for col in columns[1:]):
            var_list = "、".join(variables[:-1]) + "和" + variables[-1]
            choices = columns[0]
            if len(choices) == 1:
                limit = f"{var_list}均为{choices[0]}"
            else:
                limit = f"{var_list}各自独立地选自" + "、".join(choices[:-1]) + "或" + choices[-1]
        else:
            limit = "；".join(format_choices(variable, columns[index])
                             for index, variable in enumerate(variables))
    out.append(attach_text_frags(
        {"text": f"{start}{term}，其中 {limit}。", "role": "limit"},
        [item for row in terms for item in row],
    ))
    return out


def nested_definition_paragraphs(parent, children, labels):
    paragraphs = []
    for definition in children.get(parent["id"], ()):
        position = parent["variables"][definition["parent_index"]]
        figure = definition["figure"]
        term = labels.setdefault(figure, f"片段 A{len(labels)+1}")
        context = {"group": definition["group"], "split_id": definition["id"], "template_label": term,
                   "site_label": position, "variables": definition["variables"], "nested": True}
        paragraphs.append({"text": f"在上述{position}的取值中，符合下列任一组取值的片段如{term}所示。",
                           "role": "limit", "fragment_edit": context})
        rows = dict.fromkeys(tuple(option_values(item)) for item in definition["options"])
        for index, values in enumerate(rows, 1):
            terms = []
            for variable, value in zip(definition["variables"], values, strict=True):
                if value is None:
                    name = "H"
                elif not value.strip():
                    name = "待核对"
                else:
                    name = labels.setdefault(value, f"片段 A{len(labels)+1}")
                terms.append(f"{variable}为{name}")
            paragraphs.append({"text": f"{index}）{'，'.join(terms)}。", "role": "limit", "fragment_edit": context})
        paragraphs.extend(nested_definition_paragraphs(definition, children, labels))
    return paragraphs


def _peeled_sub_paragraphs(var_gen, labels, *, lead="在一些实施方案中，", include_self_mid=True):
    """Emit colleague-style mid-layer parent skeletons and recursive R1a -> R1b -> R1c paragraphs."""
    out = []

    def resolve_term(smi):
        simple = SUBSTITUENT_NAMES.get(re.sub(r"\[\*:\d+\]", "[*]", smi))
        if simple == "氢":
            return "H"
        if simple == "不存在":
            return "不存在"
        name = short_substituent_name(smi)
        if name:
            return name
        return labels.setdefault(smi, f"片段 A{len(labels)+1}")

    def alt(items):
        items = list(dict.fromkeys(items))
        if not items:
            return ""
        return "、".join(items[:-1]) + "或" + items[-1] if len(items) > 1 else items[0]

    def emit_mid_layer(var_label, peeled_layer, has_h=False):
        if not peeled_layer or not peeled_layer.get("peel_count"):
            return
        all_terms = [resolve_term(smi) for smi in peeled_layer.get("all_parents", ())]
        if has_h and "H" not in all_terms:
            all_terms.append("H")
        sub_terms = list(dict.fromkeys(resolve_term(smi) for smi in peeled_layer.get("substituted_parents", ())))
        if not all_terms or not sub_terms:
            return
        sub_var = peeled_layer["sub_variable"]
        verb = "选自" if len(all_terms) > 1 else "为"
        each = "各自独立地" if len(sub_terms) > 1 else ""
        sub_phrase = ("和".join(sub_terms) if len(sub_terms) <= 2 else "、".join(sub_terms[:-1]) + "和" + sub_terms[-1])
        out.append({
            "text": f"{lead}{var_label}{verb}{alt(all_terms)}，所述{sub_phrase}{each}任选地被{sub_var}取代。",
            "role": "limit",
        })

    if include_self_mid:
        emit_mid_layer(var_gen["variable"], var_gen.get("peeled_layer"), has_h=var_gen.get("has_h", False))

    for sub_var in var_gen.get("sub_variables", ()):
        if sub_var.get("l3_categories") and sub_var.get("l3_sentence"):
            out.append({"text": sub_var["l3_sentence"], "role": "upper-limit"})
        if sub_var.get("source") == "peeled":
            if sub_var.get("peeled_layer"):
                emit_mid_layer(sub_var["variable"], sub_var["peeled_layer"], has_h=sub_var.get("has_h", False))
            else:
                terms = [resolve_term(smi) for smi in sub_var.get("concrete_smiles", ())]
                if sub_var.get("has_h") and "H" not in terms:
                    terms.append("H")
                if terms:
                    verb = "选自" if len(terms) > 1 else "为"
                    out.append({"text": f"{lead}{sub_var['variable']}{verb}{alt(terms)}。", "role": "limit"})
    return out


def _preferred_l3_sentence(var_gen, preferred_names):
    """Build a patent-guided preferred narrowing sentence preserving substitution permissions."""
    if not var_gen or not preferred_names:
        return ""
    by_name = {cat["name"]: cat for cat in var_gen.get("l3_categories", ())}
    chosen = [by_name[name] for name in preferred_names if name in by_name]
    if not chosen or len(chosen) >= len(var_gen.get("l3_categories", ())):
        return ""
    names = [cat["name"] for cat in chosen]
    alt = "、".join(names[:-1]) + "或" + names[-1] if len(names) > 1 else names[0]
    verb = "优选自" if len(names) > 1 else "优选为"
    body = f"在一些实施方案中，{var_gen['variable']}{verb}{alt}"
    perm_groups = defaultdict(list)
    for cat in chosen:
        subs = tuple(cat.get("substituted_by") or ())
        if subs:
            perm_groups[subs].append(cat["name"])
    clauses = []
    for subs, cat_names in perm_groups.items():
        if len(cat_names) == 1:
            target, each = f"所述{cat_names[0]}", ""
        elif len(cat_names) == 2:
            target, each = f"所述{cat_names[0]}和{cat_names[1]}", "各自独立地"
        else:
            target = "所述" + "、".join(cat_names[:-1]) + "和" + cat_names[-1]
            each = "各自独立地"
        sub_text = "、".join(subs[:-1]) + "或" + subs[-1] if len(subs) > 1 else subs[0]
        clauses.append(f"{target}{each}任选地被{sub_text}取代")
    if clauses:
        body += "，" + "；".join(clauses)
    return body + "。"


def _site_definition_entries(combinations, labels, upper=(), *, site_names=None, site_generalization=None,
                             site_plans=None):
    """List each site's observed values as (kind, site_num, paragraph) entries."""
    names = site_names or {}
    gen_map = site_generalization or {}
    plan_map = site_plans or {}
    atoms, sites = defaultdict(dict), defaultdict(dict)
    for part in dict.fromkeys(part for combo in combinations for part in combo):
        if is_atom_variable(part):
            position, value = part.split("=", 1)
            atoms[int(position[1:])][value] = None
        else:
            positions = fragment_sites(part)
            if len(positions) > 1:
                order = fragment_endpoint_order(part)
                positions = order if set(order) == set(positions) else ()
            simple = SUBSTITUENT_NAMES.get(re.sub(r"\[\*:\d+\]", "[*]", part))
            term = {"氢": "H", "不存在": "不存在"}.get(simple)
            if term is None and len(positions) == 1:
                term = short_substituent_name(part)
            if term is None:
                term = labels.setdefault(part, f"片段 A{len(labels)+1}")
            sites[positions].setdefault(term, set()).add(part)

    def sort_terms(raw_terms):
        return sorted(
            raw_terms,
            key=lambda option: (
                0 if option == "H"
                else 1 if (option != "不存在" and not option.startswith("片段 A"))
                else 2 if option.startswith("片段 A")
                else 3
            ),
        )

    def text_fragment_map(positions, options, chosen_terms):
        if len(positions) != 1:
            return None
        mapped = {}
        for term in chosen_terms:
            if term in {"H", "不存在"} or term.startswith("片段 A"):
                continue
            smiles_set = options.get(term)
            if smiles_set:
                smiles = next(iter(smiles_set))
                mapped[term] = {"label": term, "smiles": smiles, "sites": list(positions)}
        return mapped or None

    def alternatives(values):
        values = list(values)
        return "、".join(values[:-1]) + "或" + values[-1] if len(values) > 1 else values[0]

    def display(site):
        return names.get(site, f"R{site}")

    lead = "在一些实施方案中，"
    entries = [("x", position, {"text": f"{lead}X{position}为{alternatives(atoms[position])}。", "role": "limit",
                                "scope_terms": [f"X{position}={value}" for value in atoms[position]]})
               for position in sorted(atoms)]
    definitions = defaultdict(list)
    nested_children = defaultdict(list)
    for definition in upper:
        if parent_id := definition.get("parent_id"):
            nested_children[parent_id].append(definition)
        else:
            definitions[definition["site"]].append(definition)
    for positions in sorted(sites, key=lambda value: (len(value), value)):
        options = sites[positions]
        label = "、".join(display(site) for site in positions)
        var_gen = gen_map.get(positions[0]) if len(positions) == 1 else gen_map.get(tuple(positions))
        site_plan = plan_map.get(positions[0]) if len(positions) == 1 else None
        if len(positions) == 1 and var_gen and var_gen.get("l3_categories"):
            if var_gen.get("split_clauses"):
                for clause in var_gen["split_clauses"]:
                    entries.append(("r", positions[0], {"text": clause["sentence"], "role": "upper-limit"}))
            elif var_gen.get("l3_sentence"):
                entries.append(("r", positions[0], {"text": var_gen["l3_sentence"], "role": "upper-limit"}))
            if site_plan and site_plan.get("preferred_l3"):
                pref_sentence = _preferred_l3_sentence(var_gen, site_plan["preferred_l3"])
                if pref_sentence:
                    entries.append(("r", positions[0], {"text": pref_sentence, "role": "upper-limit"}))
        elif len(positions) > 1 and var_gen and var_gen.get("l3_categories") and var_gen.get("l3_sentence"):
            entries.append(("bridge", None, {"text": var_gen["l3_sentence"], "role": "upper-limit"}))
        if len(positions) == 1 and definitions[positions[0]]:
            site_num = positions[0]
            remaining = sort_terms(options)
            partitioned = False
            for definition in definitions[site_num]:
                mapped = {row["smiles"] for option in definition["options"] for row in option["fragments"]}
                matched = [term for term in remaining if options[term] <= mapped]
                if not matched:
                    continue
                variables = "和".join(definition.get("variables", [label + "a"]))
                group = upper_definition_paragraphs(definition, labels, site_names=names)
                if definition.get("source") == "manual" and definition.get("id"):
                    context = {"group": definition["group"], "split_id": definition["id"],
                               "template_label": labels[definition["figure"]], "site_label": label,
                               "variables": definition["variables"]}
                    for paragraph in group:
                        paragraph["fragment_edit"] = context
                if partitioned:
                    group[0]["text"] = group[0]["text"].replace(lead, "在另一些实施方案中，", 1)
                entries.extend(("r", site_num, para) for para in group)
                if definition.get("id"):
                    entries.extend(("r", site_num, para) for para in
                                   nested_definition_paragraphs(definition, nested_children, labels))
                matched_para = {"text": f"{lead}上述含{variables}的{label}基团具体选自{alternatives(matched)}。",
                                "role": "limit", "scope_terms": sorted({part for term in matched for part in options[term]})}
                if tf := text_fragment_map(positions, options, matched):
                    matched_para["text_fragments"] = tf
                entries.append(("r", site_num, matched_para))
                remaining = [term for term in remaining if term not in matched]
                partitioned = True
            if partitioned:
                if remaining:
                    phrase = f"{label}不存在" if remaining == ["不存在"] else f"{label}选自{alternatives(remaining)}"
                    rem_para = {"text": f"在另一些实施方案中，{phrase}。", "role": "limit",
                                "scope_terms": sorted({part for term in remaining for part in options[term]})}
                    if tf := text_fragment_map(positions, options, remaining):
                        rem_para["text_fragments"] = tf
                    entries.append(("r", site_num, rem_para))
                if var_gen:
                    entries.extend(
                        ("r", site_num, para)
                        for para in _peeled_sub_paragraphs(var_gen, labels, lead=lead, include_self_mid=False)
                    )
                continue
        if len(positions) == 1 and var_gen and (var_gen.get("peeled_layer") or var_gen.get("sub_variables")):
            entries.extend(
                ("r", positions[0], para)
                for para in _peeled_sub_paragraphs(var_gen, labels, lead=lead, include_self_mid=True)
            )
        if not positions:
            phrase = f"{alternatives(options)}的连接位置待核对"
            entries.append(("bridge", None, {"text": f"{lead}{phrase}。", "role": "limit"}))
        elif len(positions) > 1:
            phrase = f"连接{label}的基团选自{alternatives(options)}"
            phrase += f"（图中波浪线端自左至右依次连接{label}）"
            entries.append(("bridge", None, {"text": f"{lead}{phrase}。", "role": "limit",
                                              "scope_terms": sorted({part for parts in options.values() for part in parts})}))
        elif len(options) == 1 and "不存在" in options:
            phrase = f"{label}不存在"
            entries.append(("r", positions[0], {"text": f"{lead}{phrase}。", "role": "limit",
                                                 "scope_terms": sorted(options["不存在"])}))
        else:
            values = sort_terms(options)
            phrase = f"{label}选自{alternatives(values)}"
            para = {"text": f"{lead}{phrase}。", "role": "limit",
                    "scope_terms": sorted({part for term in values for part in options[term]})}
            if tf := text_fragment_map(positions, options, values):
                para["text_fragments"] = tf
            entries.append(("r", positions[0], para))
    return entries


def site_definition_paragraphs(combinations, labels, upper=(), *, site_names=None, site_generalization=None,
                               site_plans=None):
    """List each site's observed values, keeping a bridging fragment intact."""
    return [para for _, _, para in _site_definition_entries(
        combinations, labels, upper, site_names=site_names,
        site_generalization=site_generalization, site_plans=site_plans,
    )]


def linked_formula_content(combinations, core, layout, fragment_labels, linked_figures, definitions=(), *,
                           group_name, site_names=None, site_generalization=None, site_plans=None):
    names = site_names if site_names is not None else core_site_labels(core)

    def display(site_num):
        return names.get(site_num, f"R{site_num}")

    other_bonds = linked_r_outer_bonds(core, layout)
    other_sites = Counter(other_bonds.keys())
    matches, mappings, issues = {}, [], []
    valid_ordinary = []
    linked_hydrogen = defaultdict(bool)
    linked_bonds = defaultdict(set)
    linked_text_values = defaultdict(dict)  # site_num -> {chinese_name: smiles}
    linked_groups = defaultdict(lambda: defaultdict(dict))  # site_num -> (extra_sites, order) -> {label: None}
    scope_values = defaultdict(lambda: defaultdict(set))

    for index, combo in enumerate(combinations, 1):
        try:
            values, ordinary = split_linked_r_values(combo)
            molecules = validate_linked_r_values(layout, values, other_bonds)
            external = {site: tuple(port for port in fragment_sites(value) if port in other_bonds)
                        for site, value in values.items()}
            occupied = Counter(port for ports in external.values() for port in ports)
            occupied.update(site for part in ordinary for site in fragment_sites(part))
            if occupied != other_sites:
                raise ValueError("其余取代基须逐一对应未拆分的 R 位，请核对原来的整段片段是否已替换。")
            # Validate a full row before any of its values enter the shared vocabulary.
            orders = {site: _linked_figure_order(value, layout[site], external[site], names)
                      for site, value in values.items()}
        except ValueError as exc:
            message = re.sub(r"\bR([1-9]\d*)\b", lambda match: display(int(match[1])), str(exc))
            issues.append(f"第 {index} 组取值 · {message}")
            continue

        for site, ports in layout.items():
            site_num = int(site[1:])
            site_disp = display(site_num)
            value = values[site]
            fragment = molecules[site]
            if fragment.GetNumAtoms() == 2 and any(
                atom.GetAtomicNum() == 1 and not atom.GetIsotope() for atom in fragment.GetAtoms()
            ):
                linked_hydrogen[site_num] = True
                mappings.append((site_disp, "氢", value))
                scope_values[site_num]["H"].add(f"{site}={value}")
                continue
            if (direct := direct_bond_type(fragment)) is not None:
                bond_name = DIRECT_BONDS[direct]
                linked_bonds[site_num].add(bond_name)
                mappings.append((site_disp, bond_name, value))
                scope_values[site_num][bond_name].add(f"{site}={value}")
                continue
            extra_sites = external[site]
            if not extra_sites:
                short = (short_substituent_name(value) if len(ports) == 1
                         else short_divalent_name(value) if len(ports) == 2 else None)
                if short:
                    linked_text_values[site_num][short] = value
                    mappings.append((site_disp, short, value))
                    scope_values[site_num][short].add(f"{site}={value}")
                    continue
            label = fragment_labels.setdefault(value, f"片段 A{len(fragment_labels)+1}")
            linked_figures.add(value)
            linked_groups[site_num][(extra_sites, orders[site])][label] = None
            mappings.append((site_disp, label, value))
            scope_values[site_num][label].add(f"{site}={value}")

        valid_ordinary.append(ordinary)
        ordinary_fragments, _ = fragment_definitions([ordinary], fragment_labels)
        for part in ordinary:
            if not is_atom_variable(part):
                sites, label = ordinary_fragments[part]
                mappings.append(("、".join(display(site) for site in sites), label, part))
        matches[combo] = str(index)

    def alternatives(values):
        values = list(values)
        return "、".join(values[:-1]) + "或" + values[-1] if len(values) > 1 else values[0]

    # Build clean per-site paragraphs: X sites first, then all single R sites (ordinary + linked) in numeric order, then bridges.
    paragraphs = []
    ordinary_entries = _site_definition_entries(
        valid_ordinary, fragment_labels, definitions, site_names=names,
        site_generalization=site_generalization, site_plans=site_plans,
    ) if valid_ordinary else []
    ordinary_x = [para for kind, _, para in ordinary_entries if kind == "x"]
    ordinary_single = defaultdict(list)
    for kind, site_num, para in ordinary_entries:
        if kind == "r" and site_num is not None:
            ordinary_single[site_num].append(para)
    ordinary_bridges = [para for kind, _, para in ordinary_entries if kind == "bridge"]

    paragraphs.extend(ordinary_x)

    linked_site_nums = sorted(int(site[1:]) for site in layout)
    all_single_nums = sorted(set(ordinary_single) | set(linked_site_nums))
    for site_num in all_single_nums:
        if site_num in ordinary_single:
            paragraphs.extend(ordinary_single[site_num])
        if site_num not in linked_site_nums:
            continue
        var_gen = (site_generalization or {}).get(site_num)
        site_plan = (site_plans or {}).get(site_num)
        if var_gen and var_gen.get("l3_categories"):
            if var_gen.get("split_clauses"):
                for clause in var_gen["split_clauses"]:
                    paragraphs.append({"text": clause["sentence"], "role": "upper-limit"})
            elif var_gen.get("l3_sentence"):
                paragraphs.append({"text": var_gen["l3_sentence"], "role": "upper-limit"})
            if site_plan and site_plan.get("preferred_l3"):
                pref_sentence = _preferred_l3_sentence(var_gen, site_plan["preferred_l3"])
                if pref_sentence:
                    paragraphs.append({"text": pref_sentence, "role": "upper-limit"})
        if var_gen and (var_gen.get("peeled_layer") or var_gen.get("sub_variables")):
            paragraphs.extend(_peeled_sub_paragraphs(var_gen, fragment_labels, include_self_mid=True))
        site = display(site_num)
        has_h = linked_hydrogen[site_num]
        bonds = [name for name in DIRECT_BONDS.values() if name in linked_bonds[site_num]]
        text_vals = linked_text_values[site_num]
        groups_here = linked_groups[site_num]
        if not groups_here and not has_h and not bonds and not text_vals:
            continue
        # Separate regular entries (no extra outer R sites) from bridged entries.
        regular = [(order, list(lbls)) for (extra, order), lbls in groups_here.items() if not extra]
        bridged = [(extra, order, list(lbls)) for (extra, order), lbls in groups_here.items() if extra]
        text_frag_entries = {
            name: {"label": name, "smiles": val, "sites": list(fragment_sites(val)), "linked_value": True}
            for name, val in text_vals.items()
        }
        emitted = False
        if regular:
            for idx, (order, lbls) in enumerate(regular):
                lead = "在另一些实施方案中，" if emitted else "在一些实施方案中，"
                items = list(lbls)
                attached_tf = None
                if idx == 0 and len(regular) == 1:
                    prefix = []
                    if has_h:
                        prefix.append("H")
                        has_h = False
                    prefix.extend(bonds)
                    bonds = []
                    if text_vals:
                        prefix.extend(text_vals.keys())
                        attached_tf = text_frag_entries
                        text_vals = {}
                    items = prefix + items
                verb = "选自" if len(items) > 1 else "为"
                para = {
                    "text": f"{lead}{site}{verb}{alternatives(items)}{_direction_note(order)}。",
                    "role": "limit",
                    "scope_terms": sorted({part for item in items for part in scope_values[site_num][item]}),
                    "fragment_edit": {"group": group_name, "linked_site": site_num, "site_label": site,
                                      "connections": order},
                }
                if attached_tf:
                    para["text_fragments"] = attached_tf
                paragraphs.append(para)
                emitted = True
        plain_items = []
        if has_h:
            plain_items.append("H")
        plain_items.extend(bonds)
        if text_vals:
            plain_items.extend(text_vals.keys())
        if plain_items:
            lead = "在另一些实施方案中，" if emitted else "在一些实施方案中，"
            verb = "选自" if len(plain_items) > 1 else "为"
            para = {"text": f"{lead}{site}{verb}{alternatives(plain_items)}。", "role": "limit",
                    "scope_terms": sorted({part for item in plain_items for part in scope_values[site_num][item]})}
            if text_vals:
                para["text_fragments"] = text_frag_entries
                para["fragment_edit"] = {"group": group_name, "linked_site": site_num, "site_label": site}
            paragraphs.append(para)
            emitted = True
        for extra, order, lbls in bridged:
            lead = "在另一些实施方案中，" if emitted else "在一些实施方案中，"
            joint = "、".join(display(n) for n in sorted((site_num, *extra)))
            verb = "选自" if len(lbls) > 1 else "为"
            paragraphs.append({
                "text": f"{lead}连接{joint}的基团{verb}{alternatives(lbls)}{_direction_note(order)}。",
                "role": "limit",
                "scope_terms": sorted({part for item in lbls for part in scope_values[site_num][item]}),
                "fragment_edit": {"group": group_name, "linked_site": site_num, "site_label": site,
                                  "connections": order},
            })
            emitted = True

    paragraphs.extend(ordinary_bridges)
    return paragraphs, matches, list(dict.fromkeys(mappings)), issues


def stage1_claim_body(rules, draft, inherit=False, *, upper=(), generalization=None, patent_guidance=None,
                      include_scope=False):
    references = draft["structures"]
    gen_by_group = {grp["group"]: grp for grp in (generalization or {}).get("groups", ())}
    plans_by_group = defaultdict(dict)
    for plan in (patent_guidance or {}).get("site_plans", ()):
        if plan.get("group") and plan.get("site") is not None:
            plans_by_group[plan["group"]][plan["site"]] = plan
    fragment_labels = {}
    audit_labels = {}
    mappings = []
    inputs = []
    body = []
    formulas_to_check = []
    matched_formulas = []
    fragment_inputs = defaultdict(dict)
    occurrence_inputs = defaultdict(dict)
    group_labels = {g["name"]: core_site_labels(g["core"]) for g in rules["groups"]}
    linked_figures = set()
    sub_figure_meta = {}
    active_sub_definitions = []
    issues = [item["reason"] for item in naming_issues(rules)]
    scope_definitions = []
    finite_draft = rules.get("stage") == 1 and not (inherit or generalization or upper or patent_guidance)
    write_limits = finite_draft and rules.get("write_combination_limits")
    restricted = inherited_restrictions(rules["claims"])

    def collect_scope(claim, group, paragraphs, combinations, definitions=(), errors=(), limits=None, conditions=(),
                      applicability_review=None, children=()):
        if include_scope:
            # Each occurrence has its own terms, even for two claims sharing a formula.
            exact_children = len(children) == len(definitions) and all(
                not item.get("category_max") and sub_definition_option_matches(item, option, fragment["smiles"])
                for item in children for option in item["options"] for fragment in option["fragments"]
            )
            scope_definitions.append({
                "claim_id": claim["id"],
                "parent": claim.get("parent"),
                "name": group["name"],
                "core": group["core"],
                "x_sites": atom_variable_count(group),
                "atom_choices": group.get("atom_choices"),
                "terms": sorted({term for paragraph in paragraphs for term in paragraph.get("scope_terms", ())}),
                "witness_candidates": combinations,
                "combination_limits": limits,
                "conditions": conditions,
                "applicability_review": applicability_review,
                "open_text": bool(claim.get("text")) or inherit,
                "children": children,
                "partial": bool(not exact_children or errors or generalization),
            })

    def append_definitions(paragraphs, claim_id, name):
        for paragraph in paragraphs:
            paragraph.pop("scope_terms", None)
            paragraph.setdefault("fragment_edit", {"group": name})
            paragraph["claim_id"] = claim_id
            body.append({"kind": "text", **paragraph})

    def append_scope_and_definitions(claim, group, core, layout, paragraphs, combinations, definitions, errors):
        limits = None
        applicability_review = None
        children = []
        extra, conditions = [], []
        if finite_draft and not errors:
            try:
                def short_name(value, count):
                    if count == 1:
                        return short_substituent_name(value)
                    if count == 2:
                        return short_divalent_name(value)

                emitted = read_site_terms(paragraphs, core, layout, fragment_labels, short_name)
                if emitted != {part for combo in combinations for part in combo}:
                    raise ValueError("组合限定引用了正文未完整列出的取值。")
                explicit = group["name"] in restricted[claim["id"]]
                try:
                    whole, local = clause_limits(group, combinations, explicit=explicit, write_all=write_limits)
                except ApplicabilityLimit as reason:
                    # Keep the user's combinations. Only the necessary chemical
                    # conditions can be stated until the full scope is checked.
                    whole, local = False, []
                    applicability_review = str(reason)
                    anchors = vacancy_requirements(group, emitted)
                    names = core_site_labels(core)
                    extra = [{"text": f"当{names.get(r, f'R{r}')}不存在时，X{x}须为N。", "role":"limit"}
                             for r, x in anchors.items() if x is not None]
                    labels_here = "、".join(names.get(r, f"R{r}") for r in anchors)
                    extra.append({"text": f"对于{labels_here}，{VACANCY_RULE}", "role":"limit"})
                    read_vacancy_rules(extra, anchors, names)
                if whole:
                    lines, options = combination_limit_content(combinations, core, layout, fragment_labels, linked_figures)
                    limits = read_combination_limits(lines, options, combinations, core=core, figures=fragment_labels)
                    extra.extend(lines)
                for projection in local:
                    subset = {part for row in projection for part in row}
                    lines, options = combination_limit_content(projection, core, layout, fragment_labels,
                                                              linked_figures, local=subset != emitted)
                    conditions.append(read_combination_limits(lines, options, projection, local=subset != emitted,
                                                              core=core, figures=fragment_labels))
                    extra.extend(lines)
                # Keep the original whole-row limits in a review draft even if a split fails readback.
                children = read_manual_definitions(paragraphs, definitions, core, fragment_labels,
                                                   short_substituent_name)
            except ValueError as error:
                errors = (*errors, str(error))
                formula_label = references[group["name"]]["label"]
                issues.append(f"权利要求 {number} · {formula_label} · {error}")
        collect_scope(claim, group, paragraphs, combinations, definitions, errors, limits, conditions,
                      applicability_review, children)
        for paragraph in extra:
            paragraph["fragment_edit"] = {"group": group["name"], "read_only": True}
        append_definitions([*paragraphs, *extra], claim["id"], group["name"])

    def definitions_for(group, name, reference, claim):
        if claim.get("parent"):
            return []
        upper_for_group = [item for item in upper if item["group"] == name]
        upper_sites = {item["site"] for item in upper_for_group}
        if any(item.get("parent_id") for item in group.get("sub_definitions", ())):
            group = dict(group)
            prune_group_sub_definitions(group)
        manual_for_group = [item for item in group.get("sub_definitions", []) if item["site"] not in upper_sites]
        combined = [*upper_for_group, *manual_for_group]
        by_id = {item.get("id"): item for item in combined}
        for defn in combined:
            variables = defn.get("variables", [f"R{defn['site']}a"])
            parent = by_id.get(defn.get("parent_id")) if defn.get("parent_id") else None
            meta_base = {
                "sub_definition_id": defn.get("id"),
                "sub_group": name,
                "sub_site": defn["site"],
                "sub_variables": variables,
                "sub_manual": defn.get("source") == "manual",
            }
            if parent:
                meta_base["sub_parent_variable"] = parent["variables"][defn["parent_index"]]
            sub_figure_meta[defn["figure"]] = {**meta_base, "sub_role": "template"}
            for option in defn["options"]:
                ids = [identifier for frag in option["fragments"] for identifier in frag.get("input_ids", [])]
                for identifier in ids:
                    fragment_inputs[defn["figure"]][identifier] = None
                    occurrence_inputs[claim["id"], name, defn.get("id"), None, defn["figure"]][identifier] = None
                for value in option_values(option):
                    if value:
                        sub_figure_meta.setdefault(value, {**meta_base, "sub_role": "value"})
                        for identifier in ids:
                            fragment_inputs[value][identifier] = None
                            occurrence_inputs[claim["id"], name, defn.get("id"), None, value][identifier] = None
            if defn.get("source") == "manual" and defn.get("id"):
                site_names = core_site_labels(group["core"])
                active_sub_definitions.append({
                    "id": defn["id"],
                    "group": name,
                    "formula_label": reference["label"],
                    "site": defn["site"],
                    "site_label": (parent["variables"][defn["parent_index"]] if parent
                                   else site_names.get(defn["site"], f"R{defn['site']}")),
                    "parent_id": defn.get("parent_id"),
                    "variables": variables,
                    "figure": defn["figure"],
                    "matched_count": sum(len(option["fragments"]) for option in defn["options"]),
                    "display_mode": defn.get("display_mode", "independent"),
                })
        return combined
    for claim, content in zip(rules["claims"], draft["claims"]):
        groups = {group["name"]: group for group in groups_for_claim(rules, claim)}
        number = content["number"]
        formulas, fixed = content["formulas"], content["fixed"]
        if not formulas and not fixed:
            heading = f"{number}. 范围待补充。"
            issues.append(f"权利要求 {number} 没有列出可核对的分子结构。")
        elif len(formulas) == 1 and not fixed:
            label = references[formulas[0]]["label"]
            if claim.get("parent") or inherit:
                salt = "，或其药学上可接受的盐、立体异构体" if inherit and not claim.get("parent") else ""
                heading = f"{number}. {content['subject']}，其结构如{label}所示{salt}。"
            else:
                heading = f"{number}. 一种{label}所示的化合物。"
        else:
            lead = "选自下列任一项" if formulas else "选自下列结构式所示的具体化合物"
            salt = "，或其药学上可接受的盐、立体异构体" if inherit and not claim.get("parent") else ""
            heading = f"{number}. {content['subject']}，{lead}{salt}。"
        body.append({"kind": "text", "text": heading, "role": "claim", "claim_id":claim["id"]})
        for index, name in enumerate(formulas, 1):
            reference = references[name]
            if len(formulas) > 1 or fixed:
                body.append({"kind": "text", "text": f"（{index}）{reference['label']}所示的化合物，", "role": "intro"})
            group = groups[name]
            core = molecule(group["core"])
            site_names = core_site_labels(core) if core is not None else {}
            formula = {"kind": "formula", "group": name, "label": reference["label"], "claim_id":claim["id"],
                       "smiles": group["core"], "x_sites": atom_variable_count(group),
                       "site_labels": {str(site): label for site, label in site_names.items()}}
            body.append(formula)
            if unknown := _unknown_references(group, reference):
                issues.append(f"权利要求 {number} · {reference['label']} · 限定组包含通式图未定义的变量 {'、'.join(unknown)}。")
                continue
            if evidence := read_partial_evidence(group):
                issues.append(f"权利要求 {number} · {reference['label']} · {len(evidence)} 条结构的归属待核对。")
                if group.get("combinations") is None:
                    verified = {key: parts for key, parts in group["assignments"].items() if key not in evidence}
                    if not verified:
                        continue
                    group = {**group, "assignments": verified}
            grp_gen = gen_by_group.get(name) if not claim.get("parent") else None
            site_gen = None
            if grp_gen:
                if raw_summary := (grp_gen.get("summary_paragraph") or "").strip():
                    inner = raw_summary.removeprefix("其中，").removesuffix("。")
                    clauses = [part.strip() for part in inner.split("；") if part.strip()]
                    if clauses:
                        body.append({"kind": "text", "text": "其中，", "role": "summary-lead"})
                        for idx, clause in enumerate(clauses):
                            punct = "。" if idx == len(clauses) - 1 else "；"
                            body.append({"kind": "text", "text": f"{clause}{punct}", "role": "summary-item"})
                site_gen = {}
                for var in grp_gen.get("variables", ()):
                    if var.get("site") is not None:
                        site_gen[var["site"]] = var
                    elif var.get("sites"):
                        site_gen[tuple(var["sites"])] = var
            try:
                layout = linked_r_layout(core) if core is not None else {}
            except ValueError as exc:
                issues.append(f"权利要求 {number} · {reference['label']} · {exc}")
                continue
            if layout:
                formula["linked_r"] = True
                edges = linked_r_chain(core)
                formula["linked_chain"] = bool(edges)
                if not edges and linked_r_graph(core):
                    formula["linked_graph"] = True
                formula["linked_sites"] = [site_names.get(int(site[1:]), site) for site in (chain_sites(edges) if edges else layout)]
                combos = list(dict.fromkeys(tuple(sorted(combo)) for combo in allowed_combinations(group)))
                if any(LINKED_R_VALUE.fullmatch(part) for combo in combos for part in combo):
                    definitions = definitions_for(group, name, reference, claim)
                    paragraphs, matches, entries, errors = linked_formula_content(
                        combos, core, layout, fragment_labels, linked_figures,
                        definitions=definitions, group_name=name, site_names=site_names,
                        site_generalization=site_gen, site_plans=plans_by_group.get(name),
                    )
                    if errors:
                        formula["linked_r_pending"] = True
                    append_scope_and_definitions(claim, group, core, layout, paragraphs, list(matches), definitions, errors)
                    mappings.extend((str(number), reference["label"], *entry) for entry in entries)
                    matched_formulas.append((number, reference, group, matches))
                    issues.extend(f"权利要求 {number} · {reference['label']} · {error}" for error in errors)
                    continue
                formula["linked_r_pending"] = True
            fragments, combinations, paragraphs = stage1_formula_content(group, audit_labels)
            definitions = definitions_for(group, name, reference, claim)
            emitted = site_definition_paragraphs(
                combinations, fragment_labels, definitions, site_names=site_names, site_generalization=site_gen,
                site_plans=plans_by_group.get(name),
            )
            append_scope_and_definitions(claim, group, core, layout, emitted, combinations, definitions,
                                         ("linked",) if layout else ())
            formulas_to_check.append((number, reference, group, fragments, combinations, paragraphs))
            mappings.extend((str(number), reference["label"],
                             "、".join(site_names.get(site, f"R{site}") for site in sites),
                             fragment_labels.get(smiles, label), smiles) for smiles, (sites, label) in fragments.items())
        if fixed:
            if formulas:
                body.append({"kind": "text", "text": f"（{len(formulas)+1}）下列结构式所示的具体化合物。", "role": "intro"})
            body.append({"kind": "fixed", "figures": [{"group": name, "label": references[name]["label"],
                                                        "smiles": groups[name]["core"]} for name in fixed]})
            for name in fixed:
                collect_scope(claim, groups[name], (), [()])
        if content["text"]:
            body.append({"kind": "text", "text": content["text"], "role": "plain"})
    def figure_index(labels):
        return {label: {"label": label, "smiles": smiles, "sites": fragment_sites(smiles),
                        "end_order": fragment_endpoint_order(smiles)} for smiles, label in labels.items()}

    figures = figure_index(fragment_labels)
    audit_figures = figure_index(audit_labels)
    for number, reference, group, fragments, combinations, paragraphs in formulas_to_check:
        try:
            if (core := molecule(group["core"])) is not None:
                labels(core, core=True)
            matches = audit_formula_text(reference["sites"], fragments, combinations, paragraphs, audit_figures)
        except ValueError as exc:
            issues.append(f"权利要求 {number} · {reference['label']} · {exc}")
            continue
        matched_formulas.append((number, reference, group, matches))
    fragment_site_names = {}
    for number, reference, group, matches in matched_formulas:
        group_site_names = {str(k): v for k, v in core_site_labels(group["core"]).items()}
        assignments = defaultdict(list)
        for identifier, combo in group["assignments"].items():
            key = tuple(sorted(combo))
            if key in matches:
                assignments[key].append(identifier)
                for part in combo:
                    value = match[2] if (match := LINKED_R_VALUE.fullmatch(part)) else part
                    fragment_inputs[value][identifier] = None
                    linked_site = int(match[1][1:]) if match else None
                    claim_id = rules["claims"][number - 1]["id"]
                    occurrence_inputs[claim_id, group["name"], None, linked_site, value][identifier] = None
                    if group_site_names and value not in fragment_site_names:
                        fragment_site_names[value] = group_site_names
        by_clause = defaultdict(list)
        for combo, clause in matches.items():
            by_clause[clause].extend(assignments.get(combo, ()))
        inputs.extend((str(number), reference["label"], clause, "、".join(identifiers))
                      for clause, identifiers in by_clause.items() if identifiers)
    for figure in figures.values():
        if figure["smiles"] in linked_figures:
            figure["linked_value"] = True
        if meta := sub_figure_meta.get(figure["smiles"]):
            figure.update(meta)
        if names := fragment_site_names.get(figure["smiles"]):
            figure["site_labels"] = names
        figure["input_ids"] = list(fragment_inputs[figure["smiles"]])
        figure["size"] = claim_fragment_size_class(molecule(figure["smiles"]), figure["sites"])
    def occurrence(block, smiles):
        location = block["fragment_edit"]
        name = location["group"]
        key = (block["claim_id"], name, location.get("split_id"), location.get("linked_site"), smiles)
        return {"site_labels": group_labels[name], "input_ids": list(occurrence_inputs.get(key, ()))}

    for block in body:
        if tf_map := block.get("text_fragments"):
            for entry in tf_map.values():
                entry.update(occurrence(block, entry["smiles"]))
        if block.get("role") in {"limit", "choice", "choice-heading", "subchoice"}:
            text = block["text"]
            references_in_text = [label for sequence in FRAGMENT_REFERENCE.findall(text)
                                  for label in re.split("[、或]", sequence)]
            if not references_in_text:
                continue
            parts = claim_display_parts(text, figures)
            structures = [entry for part in parts for entry in part.get("structures", ())]
            displayed_text = "".join(part["text"] if "text" in part else
                                     "".join(entry["label"] + entry["separator"] for entry in part["structures"])
                                     for part in parts)
            if displayed_text != text or [entry["label"] for entry in structures] != references_in_text:
                issues.append(f"正文中 {references_in_text[0]} 所在限定的片段插图或顺序与文字不一致。")
            else:
                block["display_parts"] = parts
                if "fragment_edit" in block:
                    block["fragment_sources"] = {
                        label: occurrence(block, figures[label]["smiles"]) for label in references_in_text
                    }
    result = {"body": body, "fragments": list(figures.values()), "mappings": mappings, "inputs": inputs,
              "sub_definitions": active_sub_definitions, "text_audit": {"ok": not issues, "issues": issues}}
    if include_scope:
        result["scope_definitions"] = scope_definitions
    return result


def claim_fragment_size_class(fragment, sites):
    if fragment is None:
        return "compact"
    heavy_atoms = fragment.GetNumHeavyAtoms()
    rings = fragment.GetRingInfo().NumRings()
    if heavy_atoms >= 23 or rings >= 5 or len(sites) >= 3:
        return "extra"
    if heavy_atoms >= 16 or (heavy_atoms >= 12 and rings >= 3):
        return "large"
    atom_labels = sum(atom.GetAtomicNum() not in (0, 1, 6) or atom.GetFormalCharge() != 0
                      or atom.GetIsotope() != 0 for atom in fragment.GetAtoms())
    stereo = (any(atom.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED for atom in fragment.GetAtoms())
              or any(bond.GetStereo() != Chem.BondStereo.STEREONONE for bond in fragment.GetBonds()))
    if heavy_atoms >= 10 or rings >= 2 or atom_labels >= 4 or stereo or len(sites) > 1:
        return "medium"
    return "compact"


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
    section = doc.sections[-1]
    row_width = (section.page_width - section.left_margin - section.right_margin) / Inches(1) - indent - 0.12
    parts = block.get("display_parts", [{"text": block["text"]}])
    if role in {"limit", "choice", "subchoice"}:
        formatting.keep_together = sum(len(p.get("structures", ())) for p in parts) <= 12
    occupied = 0
    for part in parts:
        if "text" in part:
            add_word_text(paragraph, part["text"], variable_pattern)
            # Estimate the lead text so the first pictures can share its line.
            occupied += sum(1 if ord(char) > 127 else 0.55 for char in part["text"]) * WORD_FONT_SIZE / 72
            continue
        for entry in part["structures"]:
            figure = figures[entry["label"]]
            fragment = molecule(figure["smiles"])
            if fragment is None:
                raise DraftRenderingError(f"Word 正文的{figure['label']}结构式有误，无法导出。")
            inches, width, height = claim_fragment_size(fragment, figure["size"])
            space = inches + 0.17
            if part["multiline"] and occupied and occupied + space > row_width:
                paragraph.add_run().add_break()
                occupied = 0
            draw(doc, fragment, width, height, inches, monochrome=True, substituent=True,
                 paragraph=paragraph, description=figure["label"])
            occupied += space
            if entry["separator"]:
                paragraph.add_run(entry["separator"])
    return paragraph


def add_stage1_claims(doc, draft, content, draw, dedupe=False):
    figures = {figure["label"]: figure for figure in content["fragments"]}
    variable_pattern = draft_word_variables(draft, figures.values(), content.get("body", ()))
    drawn = set()
    for block in content["body"]:
        if block["kind"] == "formula":
            if dedupe and block["label"] in drawn:
                continue
            image = add_formula_figure(doc, block["label"], {"core": block["smiles"], "x_sites": block["x_sites"]},
                                       3.7, draw=draw, strict=True)
            drawn.add(block["label"])
            if draw is add_structure_image and len(image._p.xpath(".//w:drawing")) != 1:
                raise DraftRenderingError(f"Word 正文缺少{block['label']}的通式图，无法导出。")
        elif block["kind"] == "fixed":
            groups = [{"name": figure["group"], "core": figure["smiles"]} for figure in block["figures"]]
            table = add_fixed_structures(doc, groups, draft["structures"], draw=draw)
            if draw is add_structure_image and len(table._tbl.xpath(".//w:drawing")) != len(groups):
                raise DraftRenderingError("Word 正文的固定结构图数量不一致，无法导出。")
        else:
            paragraph = add_claim_definition(doc, block, figures, draw, variable_pattern)
            if draw is add_structure_image and block.get("display_parts"):
                output = "".join((node.text or "") if node.tag == qn("w:t") else (node.get("descr") or "")
                                 for node in paragraph._p.xpath(".//w:t | .//wp:docPr"))
                if output != block["text"]:
                    raise DraftRenderingError("Word 正文的片段图或排列未通过核对，无法导出。")
            if block["role"] in {"claim", "intro", "choice-heading", "notation", "draft-note", "summary-lead"}:
                paragraph.paragraph_format.keep_with_next = True


def upper_draft_docx(project, revision, draft, upper, refs, *, draw=add_structure_image):
    doc = Document()
    doc.core_properties.title = "上位取代基实施方案草稿"
    configure_draft_styles(doc)
    section = doc.sections[0]
    section.page_width, section.page_height = Inches(8.27), Inches(11.69)
    section.top_margin = section.bottom_margin = Inches(0.88)
    section.left_margin = section.right_margin = Inches(1.03)
    doc.add_heading("上位取代基实施方案草稿", 0)
    doc.add_paragraph(f"{project['name']} · 供 IP 审阅")
    add_stage1_claims(doc, draft, draft, draw, dedupe=True)
    doc.add_page_break()
    doc.add_heading("结构与案例核对", 1)
    doc.add_paragraph(f"基础稿版本 {revision['id']}。逐图回拼核对以此版本的原始片段为准。")
    if upper.get("model"):
        doc.add_paragraph(f"生成模型 {upper['model']}。")
    elif upper.get("source") == "workbuddy_api":
        doc.add_paragraph("生成方式为 WorkBuddy 企业 Agent。")
    if upper["notice"]:
        doc.add_paragraph(upper["notice"])
    if gen := upper.get("generalization"):
        summary = gen.get("summary") or {}
        doc.add_heading("上位概括规则核对", 2)
        doc.add_paragraph(
            f"规则库共 {gen.get('rule_count', 0)} 条规则（L2 {gen.get('l2_count', 0)} + L3 {gen.get('l3_count', 0)}）。"
            f"本批非氢片段 L3 覆盖 {summary.get('covered_fragments', 0)} / {summary.get('total_fragments', 0)}"
            f"（{summary.get('coverage_pct', 100.0)}%），未覆盖 {summary.get('uncovered_fragments', 0)} 项。"
            "无实施例支撑的 L3 类别及 suggest 常见成员均未写入正文。"
        )
        for warning in summary.get("split_warnings", ()):
            doc.add_paragraph(f"拆变量提示 · {warning}")
        gen_rows = []
        for grp in gen.get("groups", ()):
            formula = draft["structures"].get(grp["group"], {}).get("label", grp["group"])
            for var in grp.get("variables", ()):
                for entry in (var, *var.get("sub_variables", ())):
                    l3_parts = []
                    for cat in entry.get("l3_categories", ()):
                        note = f"{cat['name']}（{cat['matched_count']}）"
                        if cat.get("substituted_by"):
                            note += f"[任选被{'/'.join(cat['substituted_by'])}取代]"
                        if cat.get("deuterated"):
                            note += "[含D]"
                        l3_parts.append(note)
                    if entry.get("has_h"):
                        l3_parts.append("H")
                    unc_parts = [
                        f"{item['smiles']}（{item['reason']}）" if item.get("reason") else item["smiles"]
                        for item in entry.get("uncovered", ())
                    ]
                    gen_rows.append((
                        formula,
                        entry["variable"],
                        f"{entry['covered_count']}/{entry['total_count']} ({entry['coverage_pct']}%)"
                        if entry["total_count"] else "仅 H",
                        "、".join(l3_parts) or "无",
                        "；".join(unc_parts) or "无",
                    ))
        if gen_rows:
            text_table(
                doc,
                ("式号", "变量", "覆盖率", "已支撑 L3 上位类别", "未覆盖 / 待人工确认"),
                gen_rows,
                (0.85, 0.7, 0.95, 1.9, 1.6),
                compact=True,
                split_rows=True,
            )
    references = {ref["id"]: ref for ref in refs}
    guidance = upper.get("patent_guidance") or {}
    if guidance.get("style_notes") or guidance.get("site_plans"):
        doc.add_heading("参考专利写法借鉴", 2)
        for item in guidance.get("style_notes", ()):
            doc.add_paragraph(item["note"])
            for cid in item.get("case_ids", ()):
                if cid in references:
                    add_reference(doc, references[cid], 2)
        for plan in guidance.get("site_plans", ()):
            formula = draft["structures"].get(plan["group"], {}).get("label", plan["group"])
            pref = f"（优选收窄：{'、'.join(plan['preferred_l3'])}）" if plan.get("preferred_l3") else ""
            doc.add_paragraph(f"{formula} {plan['variable']}{pref} · {plan.get('note', '')}")
            for cid in plan.get("case_ids", ()):
                if cid in references:
                    add_reference(doc, references[cid], 2)
    for item in upper["definitions"]:
        formula = draft["structures"][item["group"]]["label"]
        variables = item.get("variables", [f"R{item['site']}a"])
        site_label = f"R{item['site']}"
        pattern = word_variable_pattern([site_label, *variables])
        add_word_text(doc.add_heading(level=2), f"{formula} {site_label}（{'、'.join(variables)}）", pattern)
        add_word_text(doc.add_paragraph(), item["reason"], pattern)
        doc.add_paragraph(f"列明的子变量可还原 {len(item['options'])} 种原稿片段。")
        if item["category_max"]:
            doc.add_paragraph("上位类别可覆盖超出已列结构的范围，待核对本案支持。")
        if warning := item.get("range_source_warning"):
            doc.add_paragraph(warning)
        rows = [("；".join(f"{name}={'H' if value is None else value.strip() or '待核对'}" for name, value in zip(variables, option_values(option))),
                 row["smiles"], "、".join(row["input_ids"]))
                for option in item["options"] for row in option["fragments"]]
        text_table(doc, ("子变量取值", "可还原的本案片段", "输入编号"), rows,
                   (1.65, 2.65, 1.7), compact=True, split_rows=True, variable_columns={0: pattern})
        for identifier in item["case_ids"] + item.get("support_ids", []):
            add_reference(doc, references[identifier], 2)
    cited = {identifier for item in upper["definitions"] for identifier in item["case_ids"] + item.get("support_ids", [])}
    case_links = upper.get("case_claim_links", ())
    pair_ids = {identifier for link in case_links for identifier in link.values()}
    if case_links:
        doc.add_heading("参考专利的母项与从属项", 2)
        for link in case_links:
            parent, child = references[link["parent_id"]], references[link["child_id"]]
            doc.add_paragraph(f"{child['title']} · 母项 {parent['label']}（原件第 {parent['page']} 页）"
                              f" → 从属项 {child['label']}（原件第 {child['page']} 页）")
    other_refs = [ref for ref in refs if ref["id"] not in pair_ids]
    if other_refs and not cited:
        doc.add_heading("检索到的参考页", 2)
        for ref in other_refs:
            add_reference(doc, ref, 2)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def add_coverage_summary(doc, result):
    stereo_ids = result.get("unspecified_stereo_ids", [])
    if result.get("exact"):
        label = "按输入结构表示精确覆盖" if stereo_ids else "精确覆盖"
    elif not result:
        label = "核算尚未完成"
    elif result.get("scope") == "open" or result.get("truncated"):
        label = "已进行部分范围核算"
    else:
        label = "已核算，差异待核对"
    doc.add_paragraph(label + "。本稿供 IP 同事审阅。")
    if result:
        doc.add_paragraph(f"已生成 {result['generated_count']} 个结构。"
                          f"当前结果未匹配编号：{', '.join(result['missing_ids']) or '无'}。"
                          f"与输入集合相比的新增结构：{len(result['extras'])}。")
    if stereo_ids:
        doc.add_paragraph(f"以下 {len(stereo_ids)} 个编号按输入保留未指定的立体信息。"
                          "覆盖核算以输入文件中的结构表示为单位。")
        doc.add_paragraph("、".join(stereo_ids))


def add_stage1_document(doc, revision, rules, result, draw):
    from .stage1_validation import clean_stage1

    draft = stage1_draft(rules)
    content = stage1_claim_body(rules, draft)
    alignment = result.get("alignment")
    review_items = [label for needs_review, label in (
        (not result.get("exact"), "结构或覆盖情况"),
        (not content["text_audit"]["ok"], "变量限定或片段引用"),
        (not result.get("validation", {}).get("checks", {}).get("reference", True)
         or (alignment and alignment.get("status") != "consistent"), "通式的参考连接位置"),
    ) if needs_review]
    scope = result.get("draft_scope")
    validation = result.get("validation") or {}
    if validation.get("render_digest") and validation["render_digest"] != rendered_digest(content):
        raise DraftRenderingError("Word 正文、结构图或适用条件与核验时不同，请重新核验后再导出。")
    if validation.get("issues"):
        review_items.append("变量归属与具体片段")
    if scope and (not scope["complete"] or scope["extra_examples"] or scope["missing_ids"]):
        review_items.append("成文范围")
    passed = clean_stage1(result) and content["text_audit"]["ok"] and not review_items
    bound = revision.get("reviewed_at") and revision.get("review_matches")
    if not (passed and bound):
        paragraph = doc.add_paragraph()
        paragraph.add_run("待核对稿").bold = True
    if review_items:
        doc.add_paragraph("、".join(review_items) + "待核对。请在 MarkushLab 查看本方案的核对详情。")
        if scope and scope["extra_examples"]:
            doc.add_paragraph("逐位列出的取值可组合出已列组合之外的结构，具体示例见工作台。")
        if validation.get("issues"):
            doc.add_paragraph(f"有 {len(validation['issues'])} 项变量或具体片段待核对，来源及取值见工作台。")
    if bound:
        decision = "人工已确认本次核验结果。" if passed else "人工已确认差异，核验仍有待处理项。"
    elif revision.get("reviewed_at"):
        decision = "原审核记录与当前核验结果未能对应，需重新确认。"
    else:
        decision = "尚未人工确认。"
    program = "程序核验通过。" if passed else "程序核验尚未通过。" if validation else "尚无完整的程序核验结果。"
    doc.add_paragraph(program + decision)
    if not scope or not scope["complete"]:
        doc.add_paragraph("成文范围尚未核完。")
    for item in (scope or {}).get("claim_checks", ()):
        if (not item["complete"] or item["extra_count"]) and "checked_combinations" in item:
            total = item.get("candidate_combinations")
            suffix = f" / {total}" if total is not None else ""
            doc.add_paragraph(f"权利要求 {item['number']} 已核对 {item['checked_combinations']}{suffix} 组取值。"
                              "取值按连接位统计，包含可能受化学条件限制的搭配。")
        for reason in item.get("stop_notes", ()):
            doc.add_paragraph(reason)
        if item["extra_count"]:
            extent = "" if item["complete"] else "至少"
            doc.add_paragraph(f"权利要求 {item['number']} 已发现{extent} {item['extra_count']} 个额外结构。")
        if not item["complete"] and item["review"]:
            doc.add_paragraph(f"权利要求 {item['number']} 的成文范围待核对。{item['review'][0]}")
    if rules.get("scope") == "open":
        doc.add_paragraph("仅核算已列组合，完整范围待 IP 复核。")
    if stereo_ids := result.get("unspecified_stereo_ids"):
        doc.add_paragraph(f"{len(stereo_ids)} 条输入按原样保留未指定的立体信息。")
    prefix = [p.text for p in doc.paragraphs]
    add_stage1_claims(doc, draft, content, draw)
    return prefix, content


RELATIONS = {"independent": "独立项", "subset": "母项的真子集", "equal": "与母项范围相同",
             "empty": "空范围", "outside_parent": "超出母项", "partial": "范围关系待人工核对"}


def add_layered_document(doc, revision, rules, result, comparison, refs, draw=add_structure_image):
    draft = stage1_draft(rules)
    numbers = {claim["id"]: content["number"] for claim, content in zip(rules["claims"], draft["claims"])}
    doc.add_paragraph("IP 已确认版本" if revision["reviewed_at"] else "供 IP 审阅的待确认版本")
    if rules["scope"] == "open":
        doc.add_paragraph("部分核算。下文的结构清单仅核算列明的通式及整组取代基组合。"
                          "自由文字限定及其对保护范围的影响待 IP 复核。")
    stage3 = revision["stage"] == 3
    if (result.get("claim_blockers") or result.get("issues") or (not stage3 and result.get("missing_ids")) or
            rules["scope"] == "finite" and (not result.get("complete") or result.get("claim_issues"))):
        doc.add_paragraph("待复核。结构或条款范围存在核算问题，详见文末核对记录。")
    doc.add_heading("权利要求草稿", level=1)
    content = stage1_claim_body(rules, draft, inherit=True)
    variable_pattern = draft_word_variables(draft, content["fragments"])
    if not content["text_audit"]["ok"]:
        doc.add_paragraph("草稿的变量限定或片段引用存在差异，详见文末成文核对记录。")
    add_stage1_claims(doc, draft, content, draw, dedupe=True)

    doc.add_page_break()
    doc.add_heading("修订与结构核对记录" if stage3 else "分层修改与结构核对记录", level=1)
    doc.add_paragraph(f"本版 {revision['id']}")
    doc.add_paragraph(f"改前版本 {revision['parent_id']}")
    application = rules.get("layering_application")
    if application:
        site = f" · {application['site']}" if application.get("site") else ""
        doc.add_paragraph(f"采纳建议 {application['opinion_id']}")
        if application.get("model"):
            doc.add_paragraph(f"生成模型 {application['model']}")
        add_word_text(doc.add_paragraph(), f"权利要求 {numbers[application['claim_id']]}{site}", variable_pattern)
        add_word_text(doc.add_paragraph(), application["text"], variable_pattern)
        evidence = {ref["id"]: ref for ref in refs}
        for layer in application.get("layers", []):
            number = numbers[layer["claim_id"]]
            add_word_text(doc.add_paragraph(), f"权利要求 {number} 的限定依据 · {layer['text']}", variable_pattern)
            if not layer["evidence_ids"]:
                doc.add_paragraph("程序按基础稿结构自动收窄，未引用外部原件页。")
            for identifier in layer["evidence_ids"]:
                if ref := evidence.get(identifier):
                    doc.add_paragraph(f"{ref['title']} · {ref['label']} · 原件第 {ref['page']} 页")
    if stage3:
        retained = result.get("covered_ids", [])
        missing = result.get("missing_ids", [])
        doc.add_paragraph(f"本版覆盖 {len(retained)} 个输入编号。当前范围之外的输入编号为{'、'.join(missing) or '无'}。")
        if stereo := result.get("unspecified_stereo_ids"):
            doc.add_paragraph(f"按输入原样保留未指定立体信息的编号为{'、'.join(stereo)}。")
    else:
        add_coverage_summary(doc, result)
    doc.add_paragraph("盐、立体异构体及自由文字限定未纳入结构核算，由 IP 复核。")
    doc.add_paragraph("正文按位点列举片段。回拼与覆盖数量依据系统记录的结构，位点之间的搭配范围由 IP 复核。")
    if content["text_audit"]["ok"]:
        doc.add_paragraph("成文核对通过。已核对记录的结构规则及正文片段插图。")
    else:
        for issue in content["text_audit"]["issues"]:
            add_word_text(doc.add_paragraph(), f"成文待核对 · {issue}", variable_pattern)
    for item in result.get("claim_ranges", []):
        label = "有限范围" if item["complete"] else "部分核算"
        doc.add_paragraph(f"权利要求 {numbers[item['claim_id']]} · {label} · "
                          f"{item['structure_count']} 个结构 · {RELATIONS[item['relation']]}")
    findings = {(item["claim_id"], item["reason"]) for key in ("claim_issues", "claim_blockers")
                for item in result.get(key, [])}
    for claim_id, reason in sorted(findings):
        doc.add_paragraph(f"权利要求 {numbers[claim_id]} · {reason}")
    for item in result.get("issues", []):
        doc.add_paragraph(f"{item.get('id', '结构组合')} · {item['reason']}")
    mappings, inputs = content["mappings"], content["inputs"]
    doc.add_heading("输入编号与结构", level=2)
    text_table(doc, ("结构编号", "输入编号", "SMILES"),
               [(draft["structures"][group["name"]]["label"], "、".join(group["assignments"]) or "无", group["core"])
                for group in rules["groups"]], (1.15, 1.45, 3.4), split_rows=True, compact=True)
    if inputs:
        doc.add_heading("限定组与输入编号", level=2)
        text_table(doc, ("权利要求", "式号", "限定组", "输入编号"), inputs,
                   (0.8, 0.95, 0.65, 3.6), split_rows=True, compact=True)
    if mappings:
        doc.add_heading("取代基连接位置对照", level=2)
        text_table(doc, ("权利要求", "式号", "连接位", "名称", "片段 SMILES"), mappings,
                   (0.8, 0.95, 0.7, 1.15, 2.4), compact=True, variable_columns={2: variable_pattern})
    if comparison:
        qualifier = "有限结构" if comparison["complete"] else "已枚举的有限结构（部分核算）"
        doc.add_heading("与改前版本的结构对照", level=2)
        doc.add_paragraph(f"对照对象为{qualifier}。已有条款对照改前版本，新增从属项对照其直接母项。")
        rows = []
        for item in comparison["claims"]:
            for key, label in (("added", "新增"), ("retained", "保留"), ("removed", "移除")):
                for smiles in item[key]:
                    ids = "、".join(comparison["input_ids"].get(smiles, [])) or "—"
                    rows.append((str(numbers[item["claim_id"]]), label, ids, smiles))
        if rows:
            text_table(doc, ("权利要求", "变化", "输入编号", "结构 SMILES"), rows, (0.9, 0.6, 1.0, 3.5))
        for item in result["claim_ranges"]:
            if item.get("parent_excluded_smiles"):
                number = numbers[item["claim_id"]]
                doc.add_paragraph(f"权利要求 {number} 相对本版直接母项排除的结构")
                for smiles in item["parent_excluded_smiles"]:
                    doc.add_paragraph(smiles)


def add_reference(doc, ref, stage):
    source = f"{ref['title']} · {ref['label']} · 第 {ref['page']} 页"
    if ref.get("text_source") == "ocr":
        source += " · OCR 摘录，需回查原件"
    elif ref.get("text_source") == "llm_ocr":
        source += " · AI 原页精读，需回查原件"
    if stage < 2 or not ref.get("document_id"):
        doc.add_paragraph(f"{source} · {ref['id']}")
        return
    role = {"case": "参考案例（写法与拓展思路）", "support": "本案支持（本次拓展依据）"}[ref["kind"]]
    doc.add_paragraph(f"{role} · {source}")
    doc.add_paragraph(f"证据编号 {ref['id']} · 工作台版本记录可打开原件")


def add_prior_review(doc, rules, result, review_note):
    numbers = {claim["id"]: number for number, claim in enumerate(rules["claims"], 1)}
    before = {(row["claim_id"], row["document_id"]): row for row in rules.get("prior_review", {}).get("before", [])}
    doc.add_heading("指定现有技术对照", level=1)
    doc.add_paragraph("以下为已录入具体结构的核对结果。通式范围、文字披露、立体信息及新颖性由 IP 复核。")
    for row in result.get("prior_comparison", []):
        previous = before.get((row["claim_id"], row["document_id"]))
        current_matches = row["matches"]
        number = numbers[row["claim_id"]]
        doc.add_heading(f"权利要求 {number} 与 {row['title']}", level=2)
        metadata = " · ".join(value for value in (row.get("publication"), row.get("published")) if value)
        if metadata:
            doc.add_paragraph(metadata)
        old_count = f"改前 {len(previous['matches'])} 条命中，" if previous else ""
        doc.add_paragraph(f"{old_count}本版 {len(current_matches)} 条明确结构命中。")
        hits = {}
        for label, snapshot in (("改前", previous), ("本版", row)):
            if snapshot:
                for hit in snapshot["matches"]:
                    item = hits.setdefault(hit["evidence_id"], {"hit": hit, "stages": []})
                    item["stages"].append(label)
        for item in hits.values():
            hit = item["hit"]
            stages = "、".join(item["stages"])
            doc.add_paragraph(f"{stages}命中 · {hit['label']} · 原件第 {hit['page']} 页 · {hit['smiles']}")
            doc.add_paragraph(f"证据编号 {hit['evidence_id']}")
        for hit in row.get("stereo_review", []):
            doc.add_paragraph(f"构型待复核 · {hit['label']} · 原件第 {hit['page']} 页 · {hit['smiles']}")
        for reason in row.get("review_reasons", []):
            doc.add_paragraph(reason)
    if review_note:
        doc.add_heading("IP 复核记录", level=1)
        doc.add_paragraph(review_note)


def draft_docx(project, revision, rules, result, refs, *, comparison=None, review_note="", draw=add_structure_image):
    doc = Document()
    stage1 = revision["stage"] == 1
    configure_draft_styles(doc)
    if stage1:
        section = doc.sections[0]
        section.page_width, section.page_height = Inches(8.27), Inches(11.69)
        section.top_margin = section.bottom_margin = Inches(0.88)
        section.left_margin = section.right_margin = Inches(1.03)
        page_number = section.footer.paragraphs[0]
        page_number.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = page_number.add_run("1")
        field = OxmlElement("w:fldSimple")
        field.set(qn("w:instr"), "PAGE")
        field.append(run._r)
        page_number._p.append(field)
    else:
        doc.sections[0].top_margin = Inches(0.72)
        doc.sections[0].bottom_margin = Inches(0.7)
    title = {1: "基础马库什权利要求草稿", 2: "分层马库什权利要求草稿", 3: "现有技术对照修订权利要求草稿"}
    if stage1:
        doc.core_properties.title = title[1]
        heading = doc.add_heading("权 利 要 求 书", 0)
        heading.alignment = WD_ALIGN_PARAGRAPH.CENTER
        heading.paragraph_format.keep_with_next = True
        check = WordCheck(draw)
        try:
            prefix, content = add_stage1_document(doc, revision, rules, result, check.draw)
        except ValueError as error:
            raise DraftRenderingError(str(error)) from error
    else:
        doc.add_heading(title[revision["stage"]], 0)
        doc.add_paragraph(project["name"])
        add_layered_document(doc, revision, rules, result, comparison, refs, draw)
        if rules.get('reason'):
            doc.add_heading('本版修改理由', level=1)
            doc.add_paragraph(rules['reason'])
        if refs:
            doc.add_heading("引用与支持依据", level=1)
            for ref in refs:
                add_reference(doc, ref, revision["stage"])
        if result.get("prior_comparison"):
            add_prior_review(doc, rules, result, review_note)
    if stage1 and doc.element.body[-2].tag == qn("w:tbl"):
        # Word keeps a terminal paragraph after the last table even when it
        # has no authored text. Size it explicitly so it can fit on the page.
        tail = doc.add_paragraph()
        tail.paragraph_format.space_before = Pt(0)
        tail.paragraph_format.space_after = Pt(0)
        tail.paragraph_format.line_spacing = Pt(1)
        tail.add_run().font.size = Pt(1)
    out = io.BytesIO()
    doc.save(out)
    if stage1:
        try:
            check.verify(out.getvalue(), prefix, content["body"])
        except ValueError as error:
            raise DraftRenderingError(str(error)) from error
    return out.getvalue()

