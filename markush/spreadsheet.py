"""Read molecule rows from an Excel workbook without executing formulas."""

import io
import re
from zipfile import BadZipFile, ZipFile

from defusedxml.common import DefusedXmlException
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils.exceptions import InvalidFileException

from .chemistry import MOLECULE_ID_HEADERS, validate_molecule_rows


MAX_EXPANDED_BYTES = 64 * 1024 * 1024
TEMPLATE_ROWS = (
    ("001", "Cc1ccnc(F)c1"),
    ("002", "CCc1ccnc(F)c1"),
    ("003", "Cc1ccnc(Cl)c1"),
)


def molecule_template_xlsx():
    """Generate a clean .xlsx molecule import template with text-formatted ID cells."""
    wb = Workbook()
    ws = wb.active
    ws.title = "分子清单"
    ws.append(["编号", "SMILES"])
    header_font = Font(bold=True)
    header_fill = PatternFill(start_color="EAF4F0", end_color="EAF4F0", fill_type="solid")
    for cell in ws[1]:
        cell.font = header_font
        cell.fill = header_fill
    for identifier, smiles in TEMPLATE_ROWS:
        ws.append([identifier, smiles])
    for row_index in range(2, 501):
        ws.cell(row=row_index, column=1).number_format = "@"
    ws.column_dimensions["A"].width = 16
    ws.column_dimensions["B"].width = 42
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def populated(cell):
    value = cell.value
    return value is not None and (not isinstance(value, str) or bool(value.strip()))


def sheet_columns(sheet):
    """Read column names from the first populated row."""
    sheet.reset_dimensions()
    for line, row in enumerate(sheet.iter_rows(), 1):
        if not any(populated(cell) for cell in row):
            continue
        headers = [cell.value.strip().casefold() if isinstance(cell.value, str) else "" for cell in row]
        id_columns = [i for i, value in enumerate(headers) if value in MOLECULE_ID_HEADERS]
        smiles_columns = [i for i, value in enumerate(headers) if value == "smiles"]
        if id_columns and smiles_columns:
            if len(id_columns) > 1 or len(smiles_columns) > 1:
                raise ValueError(f"Excel 工作表「{sheet.title}」有重复的编号或 SMILES 列，请保留一列。")
            return line, id_columns[0], smiles_columns[0]
        break
    return None


def cell_text(cell, line, *, identifier=False):
    value = cell.value
    if cell.data_type == "f":
        raise ValueError(f"Excel 第 {line} 行的编号或 SMILES 是公式，请将公式单元格粘贴为值后重试。")
    if cell.data_type == "e":
        raise ValueError(f"Excel 第 {line} 行的编号或 SMILES 是错误值，请核对单元格。")
    if identifier and cell.data_type == "d":
        raise ValueError(f"Excel 第 {line} 行的编号是日期格式，请核对原编号并将该列设为文本。")
    if identifier and (type(value) is int or type(value) is float and value.is_integer()):
        value = int(value)
        zeros = re.fullmatch(r"0{2,100}", cell.number_format.split(";", 1)[0])
        return str(value).zfill(len(zeros[0])) if zeros and value >= 0 else str(value)
    return "" if value is None else str(value)


def import_xlsx(data, *, retain_unspecified=False):
    try:
        with ZipFile(io.BytesIO(data)) as archive:
            if sum(item.file_size for item in archive.infolist()) > MAX_EXPANDED_BYTES:
                raise ValueError("Excel 展开后超过 64 MB，请精简文件后重试。")
        workbook = load_workbook(io.BytesIO(data), read_only=True, keep_links=False)
        try:
            candidates = []
            for sheet in workbook.worksheets:
                if sheet.sheet_state == "visible" and (columns := sheet_columns(sheet)):
                    candidates.append((sheet, columns))
            if not candidates:
                raise ValueError("Excel 可见工作表的首个非空行需包含编号（或 ID / No.）和 SMILES 列。")
            if len(candidates) > 1:
                raise ValueError("Excel 有多张工作表包含编号和 SMILES 列，请只保留要导入的工作表。")
            sheet, (header_line, id_column, smiles_column) = candidates[0]
            rows = sheet.iter_rows(min_row=header_line + 1, max_col=max(id_column, smiles_column) + 1)
            values = (
                (line, cell_text(row[id_column], line, identifier=True), cell_text(row[smiles_column], line))
                for line, row in enumerate(rows, header_line + 1)
                if populated(row[id_column]) or populated(row[smiles_column])
            )
            return validate_molecule_rows(values, source="Excel 工作表", retain_unspecified=retain_unspecified)
        finally:
            workbook.close()
    except (BadZipFile, InvalidFileException, OSError, EOFError, KeyError, IndexError,
            SyntaxError, DefusedXmlException) as exc:
        raise ValueError("无法读取 Excel 文件，请用 Excel 另存为有效的 .xlsx 后重试。") from exc
