"""The first sheet of an Excel workbook (.xlsx), as the text cells of a table.

Cells are turned into text that the CSV reader reads the same way as Excel shows it: dates as ``2024-01-31`` and
numbers without thousands separators, so the CSV rules for dates and decimal marks apply only to values that were
typed as text.
"""

from __future__ import annotations

import datetime as dt
import io
import logging
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass, field

log = logging.getLogger(__name__)

ZIP_MAGIC = b"PK\x03\x04"
# Password-protected workbooks are saved as OLE compound files, like the Excel 97-2003 .xls format.
OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
# The unpacked size of a workbook is a few times its file size. Far more is a damaged or malicious "zip bomb".
MAX_UNPACKED_BYTES = 1024 * 1024 * 1024

PROTECTED = (
    "This Excel file is password-protected or saved in the old .xls format, which cannot be read. Remove the "
    "password, or save it as an Excel Workbook (.xlsx) or as CSV, and upload it again."
)
DAMAGED = (
    "The Excel workbook could not be read: it may be damaged or not completely saved. Open it in Excel, save it "
    "again as an Excel Workbook (.xlsx) or as CSV, and upload it again."
)
NOT_A_WORKBOOK = "The file is a ZIP archive but not an Excel workbook (.xlsx). Upload a CSV file or an Excel workbook."
TOO_LARGE = (
    "The Excel workbook is too large to read: it unpacks to more than {limit} MB. Save the sheet with the sales as "
    "CSV, or remove the other sheets, and upload it again."
)


class WorkbookError(ValueError):
    """A workbook that cannot be read; the message says why and what to do."""


@dataclass
class Sheet:
    name: str
    rows: list[tuple[int, list[str]]]  # (Excel row number, cell texts) for each row that is not empty
    other_sheets: list[str] = field(default_factory=list)  # the workbook's other visible sheets, in order


def is_workbook(data: bytes) -> bool:
    """True for an .xlsx workbook, a password-protected workbook or an old .xls file, judged by the first bytes."""
    return data.startswith(ZIP_MAGIC) or data.startswith(OLE_MAGIC)


def read_first_sheet(data: bytes) -> Sheet:
    """The first visible worksheet of a workbook. Raises ``WorkbookError`` for a file that cannot be read."""
    if data.startswith(OLE_MAGIC):
        raise WorkbookError(PROTECTED)
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = set(archive.namelist())
            unpacked = sum(info.file_size for info in archive.infolist())
    except (zipfile.BadZipFile, ValueError, EOFError) as exc:
        raise WorkbookError(DAMAGED) from exc
    if "xl/workbook.xml" not in names:
        raise WorkbookError(NOT_A_WORKBOOK)
    if unpacked > MAX_UNPACKED_BYTES:
        raise WorkbookError(TOO_LARGE.format(limit=MAX_UNPACKED_BYTES // (1024 * 1024)))

    try:
        from openpyxl import load_workbook  # only workbooks need it
    except ImportError as exc:  # an install that left it out
        raise WorkbookError(
            "This installation cannot read Excel workbooks because the openpyxl package is missing. Save the sheet "
            "as CSV and upload it, and reinstall the app to read workbooks."
        ) from exc

    try:
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:  # openpyxl raises many kinds of errors for a damaged file
        log.info("Could not open an uploaded workbook: %s", exc)
        raise WorkbookError(DAMAGED) from exc
    try:
        sheets = [sheet for sheet in book.worksheets if sheet.sheet_state == "visible"]
        if not sheets:
            raise WorkbookError("The workbook has no visible worksheet. Unhide the sheet with the sales and try again.")
        first = sheets[0]
        first.reset_dimensions()  # some programs save a wrong size for the sheet; read every row it really has
        rows = []
        for number, values in enumerate(first.iter_rows(min_row=1, values_only=True), start=1):
            cells = [cell_text(value) for value in values]
            while cells and not cells[-1].strip():
                cells.pop()
            if cells:
                rows.append((number, cells))
    except WorkbookError:
        raise
    except Exception as exc:
        log.info("Could not read an uploaded workbook: %s", exc)
        raise WorkbookError(DAMAGED) from exc
    finally:
        book.close()
    return Sheet(first.title, rows, [sheet.title for sheet in sheets[1:]])


def formulas_without_values(data: bytes, cells: Iterable[tuple[int, int]]) -> dict[tuple[int, int], str]:
    """Which of *cells* (Excel row number, column index from 0 for A) of the first visible sheet are formulas with no
    saved value, and their formulas.

    ``read_first_sheet`` reads the values Excel saved with each formula. A workbook written by a script, or by some
    ERP exports, holds formulas that were never calculated, so those cells read as empty. This reads the sheet a
    second time, keeping the formulas, only for the rows of *cells*; call it only for cells that came back empty.
    """
    wanted: dict[int, set[int]] = {}
    for row, column in cells:
        wanted.setdefault(row, set()).add(column)
    if not wanted:
        return {}
    from openpyxl import load_workbook  # read_first_sheet has already needed it

    found: dict[tuple[int, int], str] = {}
    try:
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=False)
    except Exception:  # the first read succeeded, so this is unexpected; say nothing rather than fail the upload
        log.info("Could not reopen an uploaded workbook for its formulas", exc_info=True)
        return {}
    try:
        sheet = next(sheet for sheet in book.worksheets if sheet.sheet_state == "visible")
        sheet.reset_dimensions()
        first, last = min(wanted), max(wanted)
        for number, values in enumerate(sheet.iter_rows(min_row=first, max_row=last, values_only=True), start=first):
            for column in wanted.get(number, ()):
                value = values[column] if column < len(values) else None
                formula = getattr(value, "text", value)  # array formulas come as objects holding the text
                if isinstance(formula, str) and formula.startswith("="):
                    found[(number, column)] = formula
    except Exception:
        log.info("Could not read the formulas of an uploaded workbook", exc_info=True)
    finally:
        book.close()
    return found


def cell_name(row: int, column: int) -> str:
    """The Excel name of a cell, such as C5 for row 5 of the third column."""
    from openpyxl.utils import get_column_letter  # only workbooks need it

    return f"{get_column_letter(column + 1)}{row}"


def cell_text(value: object) -> str:
    """A cell's value as text that the CSV reader takes to mean the same thing."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, dt.datetime):
        # Sales are counted per day, so the time of day is left out. Writing every date alike keeps one date format
        # for the whole column, whether or not some cells also hold a time.
        return value.strftime("%Y-%m-%d")
    if isinstance(value, (dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, (int, float)):
        return _number_text(value)
    return str(value)


def _number_text(value: int | float) -> str:
    if isinstance(value, int):
        return str(value)
    text = format(value, ".15g")  # the 15 significant digits that Excel keeps
    if "e" not in text and "." in text:
        head, decimals = text.lstrip("-").split(".")
        if len(decimals) == 3 and len(head) <= 3:
            # 12.345 could be read as twelve thousand three hundred and forty-five, as in a European CSV file.
            # 12.3450 cannot, so the cell keeps the value Excel shows.
            text += "0"
    return text
