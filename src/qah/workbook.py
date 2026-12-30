"""Excel files stay on this computer: a workbook's values go out as JSON, and a description comes back.

The service never handles an .xlsx. FORMAT is agreed with it, and anything else is refused, not guessed at.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.worksheet.datavalidation import DataValidation

from qah.errors import QahError

FORMAT = 1
DATE_KEY = "date"

Json = dict[str, Any]


def _encode(value: Any) -> Any:
    if isinstance(value, dt.datetime):
        return {DATE_KEY: value.isoformat()}
    if isinstance(value, dt.date | dt.time | dt.timedelta):
        return str(value)
    return value


def _decode(value: Any) -> Any:
    return dt.datetime.fromisoformat(value[DATE_KEY]) if isinstance(value, dict) else value


def read(path: Path) -> str:
    """Every value in the workbook, sheet by sheet, with formulas as text."""
    try:
        book = openpyxl.load_workbook(path)
        sheets = [
            {"title": sheet.title, "rows": [[_encode(v) for v in row] for row in sheet.iter_rows(values_only=True)]}
            for sheet in book.worksheets
        ]
        return json.dumps({"format": FORMAT, "sheets": sheets}, ensure_ascii=False)
    except Exception as error:  # openpyxl raises zip, XML, key and its own errors for a damaged file
        raise QahError(f"{path.name} could not be read as an Excel workbook ({type(error).__name__})") from error


def _style(cell: Any, style: Json) -> None:
    if "fill" in style:
        cell.fill = PatternFill(**style["fill"])
    if "font" in style:
        cell.font = Font(**style["font"])
    if "alignment" in style:
        cell.alignment = Alignment(**style["alignment"])
    if "border" in style:
        cell.border = Border(bottom=Side(**style["border"]["bottom"]))
    if "number_format" in style:
        cell.number_format = style["number_format"]


def _rules(sheet: Any, described: Json) -> None:
    for rule in described["rules"]:
        fill, font = PatternFill(**rule["fill"]), Font(**rule["font"])
        made = CellIsRule(operator=rule["operator"], formula=rule["formula"], fill=fill, font=font)
        sheet.conditional_formatting.add(rule["range"], made)
    for item in described["lists"]:
        choice = DataValidation(type=item["type"], formula1=item["formula"], allow_blank=item["allow_blank"])
        sheet.add_data_validation(choice)
        for cells in item["ranges"]:
            choice.add(cells)


def _layout(sheet: Any, described: Json) -> None:
    for name, width in described["widths"].items():
        sheet.column_dimensions[name].width = width
    for row, height in described["heights"].items():
        sheet.row_dimensions[int(row)].height = height
    sheet.freeze_panes, sheet.auto_filter.ref = described["freeze"], described["filter"]
    sheet.sheet_view.showGridLines = described["gridlines"]
    sheet.page_setup.orientation = described["orientation"]
    sheet.page_setup.fitToWidth, sheet.page_setup.fitToHeight = described["fit_width"], described["fit_height"]
    sheet.sheet_properties.pageSetUpPr.fitToPage = described["fit_to_page"]
    sheet.print_title_rows = described["repeat_rows"]


def build(text: str) -> openpyxl.Workbook:
    try:
        model = json.loads(text)
        if model["format"] != FORMAT:
            raise QahError("this version cannot read the workbook the service described; run: pipx upgrade siignet")
        book = openpyxl.Workbook()
        book.remove(book.worksheets[0])
        for described in model["sheets"]:
            sheet = book.create_sheet(described["title"])
            for row, column, value, style in described["cells"]:
                _style(sheet.cell(row, column, _decode(value)), model["styles"][style])
            _layout(sheet, described)
            _rules(sheet, described)
        book.calculation.fullCalcOnLoad = bool(model["recalculate"])
        return book
    except (ValueError, KeyError, TypeError, IndexError, AttributeError) as error:
        raise QahError(f"the workbook the service described could not be built ({type(error).__name__})") from error
