"""Excel workbooks (.xlsx) uploaded in place of a CSV file."""

from __future__ import annotations

import datetime as dt
import io
import sys
import zipfile

import pandas as pd
import pytest
from openpyxl import Workbook

from app.services import workbook
from app.services.csv_ingest import CsvValidationError, parse_sales_csv


def _xlsx(*sheets: tuple[str, list[list]], hidden: tuple[str, ...] = (), epoch: dt.datetime | None = None) -> bytes:
    """A workbook with the given sheets, each a name and its rows from A1 (``None`` leaves a cell empty)."""
    book = Workbook()
    book.remove(book.active)
    if epoch is not None:
        book.epoch = epoch
    for name, rows in sheets:
        sheet = book.create_sheet(name)
        for r, row in enumerate(rows, start=1):
            for c, value in enumerate(row, start=1):
                if value is not None:
                    sheet.cell(row=r, column=c, value=value)
        if name in hidden:
            sheet.sheet_state = "hidden"
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


SALES = [
    ["Date", "Product", "Units Sold", "Revenue"],
    [dt.datetime(2024, 1, 31), "Café crème", 1250, 12.345],
    [dt.datetime(2024, 2, 29, 14, 30), "Zürich mug", 980.0, 1250.5],
    [],  # an empty row in the middle of the table
    [dt.date(2024, 3, 15), "Tea towel", 3, 0.25],
]


def test_first_sheet_is_read_like_a_csv_file():
    parsed = parse_sales_csv(_xlsx(("Sales", SALES)))

    assert parsed.column_mapping == {"date": "Date", "product": "Product", "units": "Units Sold", "revenue": "Revenue"}
    frame = parsed.frame
    assert frame["date"].tolist() == [
        pd.Timestamp("2024-01-31"),
        pd.Timestamp("2024-02-29"),
        pd.Timestamp("2024-03-15"),
    ]
    assert frame["units"].tolist() == [1250.0, 980.0, 3.0]
    assert frame["revenue"].tolist() == [12.345, 1250.5, 0.25]  # 12.345 is not taken for twelve thousand
    assert frame["product"].tolist() == ["Café crème", "Zürich mug", "Tea towel"]
    assert parsed.rejected_rows == 0 and parsed.warnings == []
    assert parsed.sheet == "Sales"
    assert parsed.delimiter is None and parsed.encoding is None


def test_dates_of_a_workbook_that_counts_from_1904():
    rows = [["Month", "Units"], [dt.datetime(2024, 5, 1), 10], [dt.datetime(2024, 6, 1), 12]]
    parsed = parse_sales_csv(_xlsx(("Sheet1", rows), epoch=dt.datetime(1904, 1, 1)))
    assert parsed.frame["date"].tolist() == [pd.Timestamp("2024-05-01"), pd.Timestamp("2024-06-01")]


def test_numbers_and_dates_typed_as_text_are_read_as_in_a_csv_file():
    rows = [["Date", "Units"], ["31/01/2024", "1.250"], ["29/02/2024", "980"], ["15/03/2024", "2.500"]]
    parsed = parse_sales_csv(_xlsx(("Sheet1", rows)))
    assert parsed.date_format == "%d/%m/%Y"
    assert parsed.frame["units"].tolist() == [1.25, 980.0, 2.5]
    assert any("could mean 1250 or 1.25" in w for w in parsed.warnings)


def test_table_lower_down_the_sheet_keeps_the_excel_row_numbers():
    days = pd.date_range("2022-01-01", "2024-12-31", freq="D")
    rows: list[list] = [[], [], ["Date", "Units"]]  # the header is in row 3
    rows += [[day.to_pydatetime(), 5] for day in days]
    rows[3 + 400][0] = dt.datetime(1924, 2, 5)  # a mistyped year, in Excel row 404
    parsed = parse_sales_csv(_xlsx(("Sheet1", rows)))
    assert parsed.column_mapping["date"] == "Date"
    assert parsed.rejected_rows == 1
    assert [w for w in parsed.warnings if "1924-02-05 (row 404)" in w]


def test_cells_to_the_right_of_the_header_get_their_own_column():
    rows = [["Date", "Units"], [dt.datetime(2024, 1, 1), 5, "spare"], [dt.datetime(2024, 2, 1), 6]]
    parsed = parse_sales_csv(_xlsx(("Sheet1", rows)))
    assert parsed.frame["units"].tolist() == [5.0, 6.0]
    assert parsed.total_rows == 2 and parsed.rejected_rows == 0


def test_a_workbook_with_several_sheets_says_which_one_was_read():
    data = _xlsx(
        ("Old", [["x"]]),
        ("Sales 2024", SALES),
        ("Summary", [["Total", 2233]]),
        ("Notes", [["Checked by Ann"]]),
        hidden=("Old",),
    )
    parsed = parse_sales_csv(data)
    assert parsed.sheet == "Sales 2024"
    assert parsed.warnings[0] == (
        "Only the first sheet of the workbook, 'Sales 2024', was read; 'Summary' and 'Notes' were not. To upload "
        "another sheet, move it to the front in Excel and upload the workbook again."
    )


@pytest.mark.parametrize(
    "rows,message",
    [
        ([], "The first sheet of the workbook, 'Sheet1', is empty"),
        ([["Date", "Units"]], "The sheet 'Sheet1' has a header row but no data rows"),
    ],
)
def test_empty_sheets_are_explained(rows, message):
    with pytest.raises(CsvValidationError, match=message):
        parse_sales_csv(_xlsx(("Sheet1", rows), ("Sheet2", SALES)))


def _zip(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


@pytest.mark.parametrize(
    "data,message",
    [
        (_xlsx(("Sheet1", SALES))[:2000], "damaged"),  # cut off while saving or downloading
        (b"PK\x03\x04\x14\x00\x06\x00\x08\x00" + b"\x00" * 30, "damaged"),
        (_zip({"xl/workbook.xml": b"<workbook>not finished"}), "damaged"),
        (_zip({"word/document.xml": b"<document/>"}), "not an Excel workbook"),
        (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 504, "password-protected or saved in the old .xls format"),
    ],
)
def test_unreadable_workbooks_are_explained(data, message):
    with pytest.raises(CsvValidationError, match=message):
        parse_sales_csv(data)


def test_an_install_without_openpyxl_says_so_and_still_reads_csv_files(monkeypatch):
    monkeypatch.setitem(sys.modules, "openpyxl", None)  # makes "from openpyxl import ..." fail
    with pytest.raises(CsvValidationError, match="openpyxl package is missing. Save the sheet as CSV"):
        parse_sales_csv(_xlsx(("Sheet1", SALES)))
    assert parse_sales_csv(b"Date,Units\n2024-01-01,5\n").frame["units"].tolist() == [5.0]


def test_a_workbook_that_unpacks_to_far_more_than_its_size_is_refused(monkeypatch):
    small = _xlsx(("Sheet1", SALES))
    monkeypatch.setattr(
        workbook, "MAX_UNPACKED_BYTES", sum(i.file_size for i in zipfile.ZipFile(io.BytesIO(small)).infolist())
    )
    assert parse_sales_csv(small).rejected_rows == 0  # right at the limit
    big = _xlsx(("Sheet1", SALES), ("Big", [[f"{r}-{c}-" * 20 for c in range(20)] for r in range(20)]))
    with pytest.raises(CsvValidationError, match="too large"):
        parse_sales_csv(big)


@pytest.mark.parametrize(
    "value,text",
    [
        (None, ""),
        (1250, "1250"),
        (980.0, "980"),
        (12.345, "12.3450"),
        (-1.25, "-1.25"),
        (0.1 + 0.2, "0.3"),
        (1e20, "1e+20"),
        (True, "TRUE"),
        (dt.datetime(2024, 2, 29, 14, 30), "2024-02-29"),
        (dt.date(2024, 3, 15), "2024-03-15"),
        (dt.time(9, 15), "09:15:00"),
        ("  Gift card ", "  Gift card "),
    ],
)
def test_cell_values_become_text_the_csv_reader_reads_the_same_way(value, text):
    assert workbook.cell_text(value) == text
