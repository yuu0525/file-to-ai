"""Export workbook cell contents without launching Excel or evaluating formulas."""

import csv
from datetime import date, datetime, time
import json

from routes import WORKBOOKS

WORKBOOK_PACKAGES = {extension: "openpyxl" for extension in WORKBOOKS}
WORKBOOK_PACKAGES[".xls"] = "xlrd"


def export_sheet(output, index, name, visibility, rows):
    relative = f"sheets/sheet-{index:04d}.csv"
    row_count = width = 0
    with (output / relative).open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        for row in rows:
            values = [value.isoformat() if isinstance(value, (date, datetime, time)) else value for value in row]
            writer.writerow(values)
            row_count += 1
            width = max(width, len(values))
    return {"name": name, "visibility": visibility, "csv": relative, "rows": row_count, "max_columns": width}


def xlsx_sheets(source, output, cached_values):
    from openpyxl import load_workbook

    book = load_workbook(source, read_only=True, data_only=cached_values, keep_links=False)
    try:
        for index, sheet in enumerate(book.worksheets, 1):
            # Some exporters write an incorrect used range. Read actual row records.
            sheet.reset_dimensions()
            yield export_sheet(output, index, sheet.title, sheet.sheet_state, sheet.values)
    finally:
        book.close()


def xls_row(sheet, row_index, datemode):
    import xlrd

    for cell in sheet.row(row_index):
        if cell.ctype == xlrd.XL_CELL_DATE:
            yield xlrd.xldate_as_datetime(cell.value, datemode)
        elif cell.ctype == xlrd.XL_CELL_BOOLEAN:
            yield bool(cell.value)
        elif cell.ctype == xlrd.XL_CELL_ERROR:
            yield xlrd.error_text_from_code.get(cell.value, "#ERROR!")
        else:
            yield cell.value


def xls_sheets(source, output):
    import xlrd

    book = xlrd.open_workbook(str(source), on_demand=True)
    try:
        for index in range(book.nsheets):
            sheet = book.sheet_by_index(index)
            visibility = {0: "visible", 1: "hidden", 2: "veryHidden"}.get(sheet.visibility, "unknown")
            rows = (xls_row(sheet, row_index, book.datemode) for row_index in range(sheet.nrows))
            yield export_sheet(output, index + 1, sheet.name, visibility, rows)
            book.unload_sheet(index)
    finally:
        book.release_resources()


def convert_workbook(source, output, cached_values):
    (output / "sheets").mkdir()
    if source.suffix == ".xls":
        sheets = list(xls_sheets(source, output))
        value_mode = "xls-cache-only"
    else:
        sheets = list(xlsx_sheets(source, output, cached_values))
        value_mode = "cached-values" if cached_values else "formula-text"
    metadata = {"cell_mode": value_mode, "worksheets": sheets}
    (output / "sheets.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    lines = ["# 工作表", "", f"单元格模式 `{value_mode}`。", ""]
    for sheet in sheets:
        name = sheet["name"].replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")
        lines.append(f'- [{name}]({sheet["csv"]}) · {sheet["rows"]} 行 · {sheet["visibility"]}')
    (output / "index.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return output / "index.md"
