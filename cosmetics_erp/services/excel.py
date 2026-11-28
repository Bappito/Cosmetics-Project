"""One look for every Excel file the app produces.

A title across the top, a header row under it, and bordered bold data rows. Hebrew sheets
open right to left.
"""
from __future__ import annotations

import re
from datetime import date, datetime
from io import BytesIO

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

FONT_NAME = "Aptos Narrow"
INK = "0E2841"
_THIN = Side(style="thin", color="000000")
BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)

def _fills(title: str, header: str):
    return PatternFill("solid", fgColor=title), PatternFill("solid", fgColor=header)


# (title row, header row)
BLUE = _fills("215C98", "A6C9EC")
RED = _fills("FF0000", "E6B8B7")  # the shortage report

TITLE_FONT = Font(name=FONT_NAME, size=16, bold=True, color=INK)
HEADER_FONT = Font(name=FONT_NAME, size=13, bold=True, color=INK)
DATA_FONT = Font(name=FONT_NAME, size=11, bold=True)

# Excel's built-in short date: shown in the date order of the reader's own computer.
SHORT_DATE = "mm-dd-yy"

MIN_WIDTH, MAX_WIDTH = 14, 60
LONG_TEXT = 22
TEXT_HEADER = re.compile(r"(^|\s)(שם|תיאור|הערות|name|description|notes)(\s|$)|^(פריט|item)$", re.IGNORECASE)

# A number, optionally with a shekel or percent sign. A leading zero (a code such as 00123) stays text.
NUMBER = re.compile(
    r"^(?P<minus>-?)(?P<shekel>₪?)(?P<digits>(0|[1-9]\d{0,2}(,\d{3})+|[1-9]\d*)(\.\d+)?)(?P<percent>%?)$"
)
HEBREW = re.compile("[֐-׿]")
ISO_DATE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
DAY_FIRST_DATE = re.compile(r"^(\d{2})/(\d{2})/(\d{4})$")


def _typed(value):
    """(value, number format) as Excel should store it, so numbers add up and dates sort."""
    if value is None or value != value:  # None, NaN, NaT
        return None, None
    if isinstance(value, datetime):
        return value.date(), SHORT_DATE
    if isinstance(value, date):
        return value, SHORT_DATE
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value, "#,##0" if value == int(value) else "#,##0.###"

    text = ILLEGAL_CHARACTERS_RE.sub("", str(value)).strip()
    match = NUMBER.match(text)
    if match and sum(c.isdigit() for c in text) <= 15:
        return _number(match)

    iso, day_first = ISO_DATE.match(text), DAY_FIRST_DATE.match(text)
    if iso or day_first:
        parts = [int(p) for p in (iso or day_first).groups()]
        year, month, day = parts if iso else parts[::-1]
        try:
            if year >= 1900:
                return date(year, month, day), SHORT_DATE
        except ValueError:
            pass
    return text, None


def _number(match):
    """The number behind a matched text, with a format that shows it the way the screen did."""
    digits = match["digits"].replace(",", "")
    decimals = len(digits.partition(".")[2])
    number = float(digits) if decimals else int(digits)
    if match["minus"]:
        number = -number
    grouped = "," in match["digits"]
    shown = ("#,##0" if grouped or match["shekel"] else "0") + ("." + "0" * decimals if decimals else "")
    if match["percent"]:
        return number / 100, shown + "%"
    if match["shekel"]:
        return number, '"₪"' + shown
    return number, None if shown == "0" else shown


def _put(cell, value, number_format=None):
    cell.value = value
    if isinstance(value, str):
        # Text is always text: a name that starts with "=" must not run as a formula.
        cell.data_type = "s"
    if number_format:
        cell.number_format = number_format


def _sheet_name(title: str) -> str:
    cleaned = re.sub(r"[\[\]:*?/\\]", " ", title)
    return " ".join(cleaned.split())[:31].strip("' ") or "Sheet1"


def workbook_bytes(title: str, headers: list, rows: list, *, rtl: bool = True, fills=BLUE) -> bytes:
    """An .xlsx file with one titled table. Rows may be shorter or longer than the headers."""
    title_fill, header_fill = fills
    title = ILLEGAL_CHARACTERS_RE.sub("", str(title or "")).strip()
    headers = [ILLEGAL_CHARACTERS_RE.sub("", str(h if h is not None else "")).strip() for h in headers]
    rows = [list(r) for r in rows]
    columns = max([len(headers), 1, *(len(r) for r in rows)])

    book = Workbook()
    sheet = book.active
    sheet.title = _sheet_name(title)
    sheet.sheet_view.rightToLeft = rtl
    start = "right" if rtl else "left"
    reading = 2 if rtl else 1

    shown = [["" if v is None or v != v else str(v) for v in r] for r in rows]
    widths, is_text = [], []
    for c in range(columns):
        head = headers[c] if c < len(headers) else ""
        longest = max((len(r[c]) for r in shown if c < len(r)), default=0)
        # Header and data letters are bold, and the header is also larger.
        width = max(len(head) * 1.25, longest * 1.1) + 4
        widths.append(min(max(width, MIN_WIDTH), MAX_WIDTH))
        is_text.append(bool(TEXT_HEADER.search(head)) or longest > LONG_TEXT)
    # A title wider than a narrow table widens its columns.
    spare = len(title) * 1.5 + 4 - sum(widths)
    if spare > 0:
        widths = [w + spare / columns for w in widths]
    for c, width in enumerate(widths, start=1):
        sheet.column_dimensions[get_column_letter(c)].width = round(width, 1)

    line = 1
    if title:
        for c in range(1, columns + 1):
            cell = sheet.cell(line, c)
            cell.fill, cell.border = title_fill, BORDER
        cell = sheet.cell(line, 1)
        _put(cell, title)
        cell.font = TITLE_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center", readingOrder=reading)
        if columns > 1:
            sheet.merge_cells(start_row=line, start_column=1, end_row=line, end_column=columns)
        sheet.row_dimensions[line].height = 22
        line += 1

    if headers:
        for c in range(1, columns + 1):
            cell = sheet.cell(line, c)
            _put(cell, headers[c - 1] if c <= len(headers) else "")
            cell.font, cell.fill, cell.border = HEADER_FONT, header_fill, BORDER
            cell.alignment = Alignment(horizontal=start, vertical="center", wrap_text=True, readingOrder=reading)
        line += 1

    for row, texts in zip(rows, shown):
        for c in range(columns):
            cell = sheet.cell(line, c + 1)
            _put(cell, *_typed(row[c] if c < len(row) else None))
            cell.font, cell.border = DATA_FONT, BORDER
            too_long = c < len(texts) and len(texts[c]) * 1.1 + 4 > MAX_WIDTH
            # Hebrew text reads right to left even when it starts with a number, such as a quantity.
            hebrew = c < len(texts) and bool(HEBREW.search(texts[c]))
            cell.alignment = Alignment(
                horizontal=start if is_text[c] else "center", vertical="center", wrap_text=too_long,
                readingOrder=2 if hebrew else 0,
            )
        line += 1

    buffer = BytesIO()
    book.save(buffer)
    return buffer.getvalue()
