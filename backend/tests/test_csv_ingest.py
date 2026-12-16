from __future__ import annotations

import pandas as pd
import pytest

from app.services.csv_ingest import (
    CsvValidationError,
    _parse_number,
    detect_column_mapping,
    parse_dates,
    parse_sales_csv,
    read_csv_bytes,
    sniff_delimiter,
)


def test_parses_messy_pos_export(sample_csv, lexicon_preprocessor):
    parsed = parse_sales_csv(sample_csv, None)
    assert parsed.column_mapping == {
        "date": "Order Date",
        "units": "Units Sold",
        "revenue": "Revenue ($)",
        "category": "Product Category",
        "product": "Product Name",
        "notes": "Store Notes",
    }
    assert parsed.date_format == "%m/%d/%Y"
    assert parsed.rejected_rows == 6
    assert any("date could not be parsed" in w for w in parsed.warnings)
    assert any("units were missing" in w for w in parsed.warnings)
    frame = parsed.frame
    assert list(frame.columns) == ["date", "units", "revenue", "product", "category", "note"]
    assert frame["date"].is_monotonic_increasing
    assert frame["date"].min() == pd.Timestamp("2022-01-01")
    assert frame["revenue"].notna().all()  # "$1,234.56" style values parsed


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("1,234.50", 1234.5),
        ("$1,234.50", 1234.5),
        ("1.234,50", 1234.5),
        ("12,5", 12.5),
        ("1,234", 1234.0),
        ("(15.00)", -15.0),
        ("15-", -15.0),
        ("€ 99", 99.0),
        ("n/a", None),
        ("", None),
        ("abc", None),
    ],
)
def test_number_parsing(raw, expected):
    value = _parse_number(raw)
    if expected is None:
        assert pd.isna(value)
    else:
        assert value == pytest.approx(expected)


def test_semicolon_european_file_with_bom():
    data = "﻿Datum;Menge;Umsatz\n31.01.2024;10;1.234,50\n29.02.2024;12;99,90\n".encode()
    mapping_override = {"date": "Datum", "units": "Menge", "revenue": "Umsatz"}
    parsed = parse_sales_csv(data, None, mapping_override)
    assert parsed.delimiter == ";"
    assert parsed.frame["units"].tolist() == [10.0, 12.0]
    assert parsed.frame["revenue"].tolist() == pytest.approx([1234.5, 99.9])
    assert parsed.frame["date"].dt.strftime("%Y-%m-%d").tolist() == ["2024-01-31", "2024-02-29"]


def test_day_first_dates_detected():
    series = pd.Series(["25/12/2023", "01/02/2024", "13/02/2024"])
    parsed, fmt = parse_dates(series)
    assert fmt == "%d/%m/%Y"
    assert parsed.dt.month.tolist() == [12, 2, 2]


def _sales_csv(dates) -> bytes:
    return ("Date,Units\n" + "".join(f"{d},{100 + i}\n" for i, d in enumerate(dates))).encode()


MONTHS = pd.date_range("2023-01-01", periods=24, freq="MS")


@pytest.mark.parametrize("style", ["%d/%m/%Y", "%m/%d/%Y", "%d-%m-%Y", "%m-%d-%Y", "%d/%m/%y", "%d/%m/%Y %H:%M"])
def test_monthly_file_keeps_every_month_in_either_day_order(style):
    parsed = parse_sales_csv(_sales_csv(MONTHS.strftime(style)))
    assert parsed.date_format == style
    assert list(parsed.frame["date"]) == list(MONTHS)


def test_monthly_file_with_an_unreadable_date_is_still_read_day_first():
    parsed = parse_sales_csv(_sales_csv([*MONTHS.strftime("%d/%m/%Y"), "unknown"]))
    assert parsed.frame["date"].dt.to_period("M").nunique() == 24
    assert parsed.rejected_rows == 1


def test_dates_that_fit_both_day_orders_are_explained():
    day_first = parse_sales_csv(_sales_csv(MONTHS.strftime("%d/%m/%Y")))
    assert [w for w in day_first.warnings if "day/month/year" in w and "01/02/2023 is 1 February 2023" in w]
    month_first = parse_sales_csv(_sales_csv(["02/03/2024", "02/04/2024", "02/05/2024"]))
    assert month_first.date_format == "%m/%d/%Y"
    assert [w for w in month_first.warnings if "month/day/year" in w and "02/03/2024 is 3 February 2024" in w]


@pytest.mark.parametrize("style", ["%d/%m/%Y", "%m/%d/%Y", "%Y-%m-%d"])
def test_daily_file_is_read_without_a_date_warning(style):
    days = pd.date_range("2024-01-01", periods=90, freq="D")
    parsed = parse_sales_csv(_sales_csv(days.strftime(style)))
    assert parsed.date_format == style
    assert list(parsed.frame["date"]) == list(days)
    assert parsed.warnings == []


def test_month_only_dates():
    series = pd.Series(["Jan 2024", "Feb 2024", "Mar 2024"])
    parsed, fmt = parse_dates(series)
    assert fmt == "%b %Y"
    assert parsed.dt.month.tolist() == [1, 2, 3]


def test_ambiguous_sales_header_maps_to_units():
    data = b"Month,Sales\n2024-01-01,100\n2024-02-01,110\n"
    parsed = parse_sales_csv(data)
    assert parsed.column_mapping["units"] == "Sales"
    assert parsed.column_mapping["date"] == "Month"


def test_content_based_fallback_for_unusual_headers():
    data = b"When,How Many,Label\n2024-01-01,5,a\n2024-01-02,7,b\n2024-01-03,9,c\n"
    parsed = parse_sales_csv(data)
    assert parsed.column_mapping["date"] == "When"
    assert parsed.column_mapping["units"] == "How Many"
    assert parsed.mapping_methods["date"] == "content"


def test_semantic_mapping_pass_uses_preprocessor(hashing_preprocessor):
    frame = pd.DataFrame(
        {"Txn Timestamp": ["2024-01-01", "2024-01-02"], "Qty Shipped": ["3", "4"], "Remarks": ["promo", ""]}
    )
    mapping, methods = detect_column_mapping(frame, hashing_preprocessor)
    assert mapping["date"] == "Txn Timestamp"
    assert mapping["units"] == "Qty Shipped"
    assert mapping["notes"] == "Remarks"


def test_missing_required_columns_has_helpful_message():
    data = b"Product,Colour\nA,red\nB,blue\n"
    with pytest.raises(CsvValidationError) as err:
        parse_sales_csv(data)
    message = str(err.value)
    assert "date column" in message and "Columns found: Product, Colour" in message


def test_override_with_unknown_column_rejected():
    with pytest.raises(CsvValidationError, match="does not exist"):
        parse_sales_csv(b"Date,Units\n2024-01-01,1\n", None, {"units": "Qty"})
    with pytest.raises(CsvValidationError, match="Unknown field"):
        parse_sales_csv(b"Date,Units\n2024-01-01,1\n", None, {"colour": "Units"})


@pytest.mark.parametrize(
    "data,message",
    [
        (b"", "empty"),
        (b"   \n  ", "empty"),
        (b"Date,Units\n", "no data rows"),
        (b"\x00\x01\x02binary", "binary"),
        (b"Date,Units\nnot-a-date,abc\nfoo,bar\n", "Could not find"),
    ],
)
def test_invalid_files(data, message):
    with pytest.raises(CsvValidationError, match=message):
        parse_sales_csv(data)


def test_negative_units_and_future_rows_warned():
    data = b"Date,Units\n2024-01-01,10\n2024-01-02,-2\n2999-01-01,5\n"
    parsed = parse_sales_csv(data)
    assert len(parsed.frame) == 2
    assert any("negative units" in w for w in parsed.warnings)
    assert any("future" in w for w in parsed.warnings)


def test_duplicate_and_blank_headers_are_made_unique():
    frame, _, _ = read_csv_bytes(b"Date,Units,Units,\n2024-01-01,1,2,x\n")
    assert len(set(frame.columns)) == 4
    assert list(frame.columns)[:2] == ["Date", "Units"]


def test_sniff_delimiter_tab_and_pipe():
    assert sniff_delimiter("a\tb\n1\t2\n") == "\t"
    assert sniff_delimiter("a|b\n1|2\n") == "|"
