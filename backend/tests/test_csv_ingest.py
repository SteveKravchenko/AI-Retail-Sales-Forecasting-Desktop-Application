from __future__ import annotations

import tracemalloc

import pandas as pd
import pytest

from app.services.csv_ingest import (
    CsvValidationError,
    _first_lines,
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


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("1.234.567", 1234567.0),
        ("1,23,45,678", 12345678.0),
        ("31.01.2024", None),
        ("1.2.3", None),
        ("0.750", 0.75),
        ("0,750", 0.75),
        ("1234.567", 1234.567),
    ],
)
def test_number_parsing_reads_the_decimal_mark_from_the_value(raw, expected):
    value = _parse_number(raw)
    if expected is None:
        assert pd.isna(value)
    else:
        assert value == pytest.approx(expected)


@pytest.mark.parametrize(
    "raw,decimal,expected",
    [
        ("1.250", ".", 1.25),
        ("1.250", ",", 1250.0),
        ("1,250", ".", 1250.0),
        ("1,250", ",", 1.25),
        ("-1.250", ",", -1250.0),
        ("12.5", ",", 12.5),  # the value shows its own decimal mark, whatever the column uses
        ("1.234,50", ".", 1234.5),
    ],
)
def test_number_parsing_uses_the_column_style_only_when_the_value_is_ambiguous(raw, decimal, expected):
    assert _parse_number(raw, decimal) == pytest.approx(expected)


@pytest.mark.parametrize(
    "raw", ["inf", "Infinity", "-inf", "-Infinity", "+inf", "nan", "NaN", "1e400", "-1e400", "2e18", "(1e19)"]
)
def test_infinite_and_impossible_numbers_count_as_missing(raw):
    assert pd.isna(_parse_number(raw))


@pytest.mark.parametrize("raw,expected", [("1e18", 1e18), ("1.5e3", 1500.0), ("-2E2", -200.0)])
def test_numbers_in_scientific_notation_are_read(raw, expected):
    assert _parse_number(raw) == pytest.approx(expected)


def test_rows_with_infinite_units_are_skipped_with_the_usual_warning():
    good = "".join(f"2024-01-{day:02d},10,20\n" for day in range(1, 11))
    data = f"Date,Units,Revenue\n{good}2024-01-11,inf,30\n2024-01-12,1e400,40\n2024-01-13,5,Infinity\n".encode()
    parsed = parse_sales_csv(data)
    assert parsed.frame["units"].tolist() == [10.0] * 10 + [5.0]
    assert parsed.frame["revenue"].iloc[0] == 20.0 and pd.isna(parsed.frame["revenue"].iloc[-1])
    assert parsed.rejected_rows == 2
    assert (
        "2 row(s) skipped because units were missing, not numeric or impossibly large: 'inf' (line 12), '1e400' "
        "(line 13)." in parsed.warnings
    )


def test_german_file_reads_dots_as_thousands():
    data = b"Datum;Menge;Umsatz\n01.01.2024;1.250;2.500,00\n02.01.2024;980;1.960,00\n"
    parsed = parse_sales_csv(data, None, {"date": "Datum", "units": "Menge", "revenue": "Umsatz"})
    assert parsed.frame["units"].sum() == 2230
    assert parsed.frame["revenue"].tolist() == [2500.0, 1960.0]
    assert parsed.warnings == []


# Exports from tills, shop systems and ERPs in the languages whose dates and numbers the app reads, as
# (date, units, revenue, category, product) headers.
EUROPEAN_HEADERS = {
    "German": ("Datum", "Menge", "Umsatz", "Kategorie", "Artikel"),
    "German ERP": ("Belegdatum", "Verkaufte Menge", "Erlös", "Warengruppe", "Artikelbezeichnung"),
    "German till": ("Verkaufsdatum", "Stückzahl", "Umsatz (€)", "Produktgruppe", "Bezeichnung"),
    "French": ("Date", "Quantité", "Chiffre d'affaires", "Catégorie", "Produit"),
    "French shop": ("Date de vente", "Qté vendue", "Montant", "Famille", "Désignation"),
    "Spanish": ("Fecha", "Cantidad", "Importe", "Categoría", "Producto"),
    "Spanish shop": ("Fecha de venta", "Unidades vendidas", "Importe total", "Familia", "Descripción"),
    "Italian": ("Data", "Quantità", "Fatturato", "Categoria", "Prodotto"),
    "Italian shop": ("Data vendita", "Pezzi venduti", "Importo", "Reparto", "Articolo"),
    "Dutch": ("Datum", "Aantal", "Omzet", "Categorie", "Artikel"),
    "Dutch shop": ("Verkoopdatum", "Aantal verkocht", "Bedrag", "Productgroep", "Omschrijving"),
    "capitals without accents": ("DATUM", "QUANTITE", "CHIFFRE D AFFAIRES", "CATEGORIE", "PRODUIT"),
}
FIELDS = ("date", "units", "revenue", "category", "product")


def _european_csv(headers, days=pd.date_range("2024-01-01", "2024-06-30")) -> bytes:
    rows = [f"{d:%d.%m.%Y};{10 + i % 5};{(10 + i % 5) * 3},50;Obst;Äpfel {i % 3}" for i, d in enumerate(days)]
    return (";".join(headers) + "\n" + "\n".join(rows) + "\n").encode()


@pytest.mark.parametrize("headers", EUROPEAN_HEADERS.values(), ids=EUROPEAN_HEADERS.keys())
def test_headers_in_other_european_languages_are_found_by_name(headers, lexicon_preprocessor):
    for preprocessor in (None, lexicon_preprocessor):
        parsed = parse_sales_csv(_european_csv(headers), preprocessor)
        assert parsed.column_mapping == dict(zip(FIELDS, headers, strict=True))
        assert set(parsed.mapping_methods.values()) <= {"synonym", "fuzzy"}
        assert parsed.frame["units"].sum() == sum(10 + i % 5 for i in range(182))
        assert parsed.frame["category"].unique().tolist() == ["Obst"]


PRICES = ["Preis", "Stückpreis", "Verkaufspreis", "Einkaufspreis", "Kosten", "Prix", "Prix unitaire", "Coût"]
PRICES += ["Precio", "Precio unitario", "Coste", "Prezzo", "Prezzo unitario", "Costo", "Prijs", "Verkoopprijs"]


@pytest.mark.parametrize("price", PRICES)
def test_a_price_named_in_another_language_is_never_the_units_or_the_revenue(price, lexicon_preprocessor):
    for preprocessor in (None, lexicon_preprocessor):
        with_units = parse_sales_csv(_european_csv(("Datum", "Menge", price, "Kategorie", "Artikel")), preprocessor)
        assert with_units.column_mapping["units"] == "Menge"
        assert "revenue" not in with_units.column_mapping
        with pytest.raises(CsvValidationError, match="Could not find a units sold / quantity column"):
            parse_sales_csv(f"Datum;{price}\n01.01.2024;2,50\n02.01.2024;3,10\n".encode(), preprocessor)


@pytest.mark.parametrize("header", ["Ventas", "Ventes", "Vendite", "Verkauf", "Verkoop"])
def test_sales_in_another_language_are_the_units_only_when_no_column_says_units(header):
    alone = parse_sales_csv(f"Fecha;{header}\n01.01.2024;12\n02.01.2024;13\n".encode())
    assert alone.column_mapping == {"date": "Fecha", "units": header}
    beside = parse_sales_csv(_european_csv(("Fecha", "Cantidad", header, "Familia", "Producto")))
    assert beside.column_mapping["units"] == "Cantidad" and "revenue" not in beside.column_mapping


@pytest.mark.parametrize(
    "column", ["Filiale", "Woche", "Kalenderwoche", "Jahr", "Semaine", "Magasin", "Semana", "Tienda"]
)
def test_a_store_or_week_named_in_another_language_is_never_the_units(column):
    with pytest.raises(CsvValidationError, match="Could not find a units sold / quantity column"):
        parse_sales_csv(f"Datum;{column}\n01.01.2024;12\n08.01.2024;13\n".encode())


def test_german_file_without_decimals_is_settled_by_delimiter_and_dates():
    data = b"Datum;Menge\n01.01.2024;1.250\n02.01.2024;980\n03.01.2024;1.020\n"
    parsed = parse_sales_csv(data, None, {"date": "Datum", "units": "Menge"})
    assert parsed.frame["units"].tolist() == [1250.0, 980.0, 1020.0]
    assert parsed.warnings == []


def test_european_file_keeps_real_decimals():
    data = b"Datum;Menge;Umsatz\n01.01.2024;0,750;12,5\n02.01.2024;1.250;1.234,50\n"
    parsed = parse_sales_csv(data, None, {"date": "Datum", "units": "Menge", "revenue": "Umsatz"})
    assert parsed.frame["units"].tolist() == [0.75, 1250.0]
    assert parsed.frame["revenue"].tolist() == [12.5, 1234.5]


def test_french_file_reads_commas_as_decimals():
    data = "Date;Quantité;CA\n31/01/2024;1 250;2 500,00\n29/02/2024;1,250;99,90\n".encode()
    parsed = parse_sales_csv(data, None, {"date": "Date", "units": "Quantité", "revenue": "CA"})
    assert parsed.frame["units"].tolist() == [1250.0, 1.25]
    assert parsed.frame["revenue"].tolist() == [2500.0, 99.9]
    assert parsed.warnings == []


def test_us_file_reads_dots_as_decimals():
    data = b'Date,Units,Revenue\n01/31/2024,"1,250","2,500.00"\n02/29/2024,1.250,99.90\n03/31/2024,12.5,0.750\n'
    parsed = parse_sales_csv(data)
    assert parsed.frame["units"].tolist() == [1250.0, 1.25, 12.5]
    assert parsed.frame["revenue"].tolist() == [2500.0, 99.9, 0.75]
    assert parsed.warnings == []


def test_number_style_from_another_column_settles_the_units():
    # Tab-delimited with ISO dates gives no hint, but the revenue column shows decimal commas.
    data = b"Date\tUnits\tRevenue\n2024-01-01\t1.250\t2.500,00\n2024-01-02\t980\t1.960,00\n"
    parsed = parse_sales_csv(data)
    assert parsed.frame["units"].tolist() == [1250.0, 980.0]
    assert parsed.warnings == []


@pytest.mark.parametrize(
    "data",
    [
        "Date\tUnits\n2024-01-01\t1.250\n2024-01-02\t980\n",  # no hint at all
        "Date;Units\n01/31/2024;1.250\n02/29/2024;980\n",  # European delimiter, US dates
    ],
)
def test_ambiguous_numbers_are_explained(data):
    parsed = parse_sales_csv(data.encode())
    assert parsed.frame["units"].tolist() == [1.25, 980.0]
    assert [w for w in parsed.warnings if "1.250" in w and "1250" in w and "1.25" in w and "Units" in w]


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


# German and Swiss ERP exports write dotted dates with a time, such as 01.02.2023 00:00:00. Dots are never month first.
DOTTED_WITH_TIME = ["%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M"]
# Day-first dates with a time as spreadsheets, tills and databases write them. Sales are counted by day, so the time
# is set aside and the date read like the same date without one.
DAY_FIRST_WITH_TIME = [
    *DOTTED_WITH_TIME,
    "%d/%m/%Y %H:%M",
    "%d/%m/%Y %H:%M:%S",
    "%d/%m/%Y %H:%M:%S.000",  # SQL Server
    "%d/%m/%Y %I:%M:%S %p",
    "%d/%m/%y %H:%M",  # Excel in the UK
    "%d-%m-%Y %H:%M",
    "%d-%m-%Y %H:%M:%S",
    "%d-%m-%Y %I:%M %p",
    "%d.%m.%y",
    "%d.%m.%y %H:%M",
]


def _date_part(style: str) -> str:
    """The format the date of *style* is read with: the time after it is set aside."""
    return style.split(" ")[0]


@pytest.mark.parametrize(
    "style", ["%d/%m/%Y", "%m/%d/%Y", "%d-%m-%Y", "%m-%d-%Y", "%d/%m/%y", "%d-%m-%y", *DAY_FIRST_WITH_TIME]
)
def test_monthly_file_keeps_every_month_in_either_day_order(style):
    parsed = parse_sales_csv(_sales_csv(MONTHS.strftime(style)))
    assert parsed.date_format == _date_part(style)
    assert list(parsed.frame["date"]) == list(MONTHS)
    assert not [w for w in parsed.warnings if "have no rows at all" in w]


@pytest.mark.parametrize("style", ["%m/%d/%Y %H:%M:%S", "%m/%d/%Y %I:%M:%S %p", "%m/%d/%y %I:%M %p"])
def test_us_dates_with_a_time_are_still_read_month_first(style):
    parsed = parse_sales_csv(_sales_csv(MONTHS.strftime(style)))
    assert parsed.date_format == _date_part(style)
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


def test_dates_with_a_time_that_fit_both_day_orders_are_explained_as_written():
    parsed = parse_sales_csv(_sales_csv(["02/03/2024 10:00:00", "02/04/2024 10:00:00", "02/05/2024 10:00:00"]))
    assert parsed.date_format == "%m/%d/%Y"
    assert [w for w in parsed.warnings if "month/day/year" in w and "02/03/2024 10:00:00 is 3 February 2024" in w]


def test_a_column_with_and_without_times_is_read_with_one_date_format():
    stamps = [f"{month:%d/%m/%Y}" + (" 09:30" if i % 2 else "") for i, month in enumerate(MONTHS)]
    parsed = parse_sales_csv(_sales_csv(stamps))
    assert parsed.date_format == "%d/%m/%Y"
    assert list(parsed.frame["date"]) == list(MONTHS)


@pytest.mark.parametrize("style", ["%d/%m/%Y", "%m/%d/%Y", "%Y-%m-%d", "%d.%m.%Y", *DAY_FIRST_WITH_TIME])
def test_daily_file_is_read_without_a_date_warning(style):
    days = pd.date_range("2024-01-01", periods=90, freq="D")
    parsed = parse_sales_csv(_sales_csv(days.strftime(style)))
    assert parsed.date_format == _date_part(style)
    assert list(parsed.frame["date"]) == list(days)
    assert parsed.warnings == []


@pytest.mark.parametrize("style", DOTTED_WITH_TIME)
def test_dotted_dates_with_a_time_say_the_numbers_use_a_decimal_comma(style):
    # A tab-delimited file gives no hint, so the German date style settles 1.250 as 1250, as it does without the time.
    days = pd.date_range("2024-01-01", periods=3, freq="D").strftime(style)
    data = f"Datum\tMenge\n{days[0]}\t1.250\n{days[1]}\t980\n{days[2]}\t1.020\n".encode()
    parsed = parse_sales_csv(data, None, {"date": "Datum", "units": "Menge"})
    assert parsed.frame["units"].tolist() == [1250.0, 980.0, 1020.0]
    assert parsed.warnings == []


# Web shops and payment systems export ISO timestamps with a time zone. Each sale stays on the day written in the file:
# 23:30 at -05:00 converted to UTC would be the next day.
ZONED_STAMPS = [
    "{:%Y-%m-%d}T10:00:00Z",
    "{:%Y-%m-%d}T10:00:00+01:00",
    "{:%Y-%m-%d}T23:30:00-05:00",
    "{:%Y-%m-%d} 10:00:00 +0100",
    "{:%Y-%m-%d}T10:00:00.250Z",
    "{:%Y-%m-%d} 10:00 UTC",
]
DAYS_2024 = pd.date_range("2024-01-01", "2024-12-31", freq="D")


@pytest.mark.parametrize("stamp", ZONED_STAMPS)
def test_dates_with_a_time_zone_keep_the_day_written(stamp):
    parsed = parse_sales_csv(_sales_csv([stamp.format(day) for day in DAYS_2024]))
    assert list(parsed.frame["date"]) == list(DAYS_2024)
    assert parsed.warnings == []


@pytest.mark.parametrize(
    "zone",
    [
        lambda i, day: "+02:00" if 4 <= day.month <= 10 else "+01:00",  # a year in Germany: CET and CEST
        lambda i, day: "Z" if i % 2 else "",  # zoned and plain dates in one file
    ],
    ids=["summer and winter time", "zoned and plain"],
)
def test_a_file_that_mixes_time_zones_keeps_the_days_written(zone):
    stamps = [f"{day:%Y-%m-%d}T10:00:00{zone(i, day)}" for i, day in enumerate(DAYS_2024)]
    parsed = parse_sales_csv(_sales_csv(stamps))
    assert list(parsed.frame["date"]) == list(DAYS_2024)
    assert parsed.warnings == []


# Tills and ERP systems that name the zone after the time. The name is set aside with the time, so each sale stays on
# the day written, whatever the abbreviation means where the file was made.
NAMED_ZONE_STAMPS = [
    "{:%Y-%m-%d %H:%M:%S} EST",
    "{:%Y-%m-%dT%H:%M:%S} AEDT",
    "{:%d.%m.%Y %H:%M} CET",
    "{:%d.%m.%Y %H:%M:%S} MESZ",  # German summer time
    "{:%d/%m/%Y %H:%M} BST",
    "{:%m/%d/%Y %I:%M %p} EST",
    "{:%m/%d/%Y %I:%M:%S %p} PDT",
]


@pytest.mark.parametrize("stamp", NAMED_ZONE_STAMPS)
def test_dates_with_a_named_time_zone_keep_the_day_written(stamp):
    # 22:30 is late enough to land on the next day if the zone were converted to UTC.
    parsed = parse_sales_csv(_sales_csv([stamp.format(day + pd.Timedelta("22:30:00")) for day in DAYS_2024]))
    assert list(parsed.frame["date"]) == list(DAYS_2024)
    assert parsed.warnings == []


def test_am_and_pm_before_a_named_zone_are_read_as_part_of_the_time():
    parsed, fmt = parse_dates(
        pd.Series(["01/15/2024 10:00 PM EST", "01/16/2024 9:15 AM EST", "01/17/2024 12:00 AM CST"])
    )
    assert fmt == "%m/%d/%Y"
    assert parsed.tolist() == [pd.Timestamp("2024-01-15"), pd.Timestamp("2024-01-16"), pd.Timestamp("2024-01-17")]


@pytest.mark.parametrize(
    "value",
    [
        "2024-01-05 10:00 Sale",  # a note, not a zone name in capitals
        "2024-01-05 10:00 closed early",
        "2024-01-05 10:00 CLOSED",  # longer than a zone name
        "2024-01-05 10:00 EST late",
        "2024-01-05 EST",  # a zone name without a time
    ],
)
def test_text_after_a_date_that_is_not_a_zone_name_leaves_the_value_unreadable(value):
    parsed, _ = parse_dates(pd.Series([value]))
    assert parsed.isna().all()


def test_compact_iso_dates_with_mixed_zones_are_read_without_the_zone():
    # No separators, so the zone is left to the free-form parser, which cannot hold +01:00 and +02:00 in one column.
    parsed, fmt = parse_dates(pd.Series(["20240105T100000+0100", "20240706T233000+0200", "20240707T100000Z"]))
    assert fmt == "mixed"
    assert parsed.tolist() == [
        pd.Timestamp("2024-01-05 10:00"),
        pd.Timestamp("2024-07-06 23:30"),
        pd.Timestamp("2024-07-07 10:00"),
    ]


# Retail systems that report by ISO week write the week, such as 2024-W05 or 2024W05, instead of a date. A week is read
# as the Monday that starts it, like the same file dated by its Mondays, so it counts in the month of its Monday.
WEEKS = pd.date_range("2023-01-02", periods=104, freq="W-MON")  # 2023-W01 to 2024-W52


def _monthly_units(parsed) -> pd.Series:
    return parsed.frame.groupby(parsed.frame["date"].dt.to_period("M"))["units"].sum()


@pytest.mark.parametrize("label", ["%G-W%V", "%GW%V"], ids=["2024-W05", "2024W05"])
def test_a_weekly_file_with_iso_week_labels_is_read_like_the_same_file_dated_by_its_mondays(label):
    by_week = parse_sales_csv(_sales_csv(WEEKS.strftime(label)).replace(b"Date,", b"Week,", 1))
    by_monday = parse_sales_csv(_sales_csv(WEEKS.strftime("%Y-%m-%d")))
    assert by_week.column_mapping["date"] == "Week"
    assert list(by_week.frame["date"]) == list(WEEKS)
    pd.testing.assert_series_equal(_monthly_units(by_week), _monthly_units(by_monday))
    assert by_week.rejected_rows == 0
    assert by_week.warnings == by_monday.warnings == []


@pytest.mark.parametrize(
    "label,monday",
    [
        ("2024-W05", "2024-01-29"),
        ("2024W05", "2024-01-29"),
        ("2024-w05", "2024-01-29"),
        ("2020-W53", "2020-12-28"),  # 2020 has 53 ISO weeks
        ("2020-W01", "2019-12-30"),  # a week counts in the month of its Monday
        ("2025-W01", "2024-12-30"),
    ],
)
def test_a_week_label_is_read_as_the_monday_that_starts_the_week(label, monday):
    parsed, _ = parse_dates(pd.Series([label]))
    assert parsed.tolist() == [pd.Timestamp(monday)]


@pytest.mark.parametrize("label", ["2021-W53", "2024-W00", "2024-W54"])
def test_a_week_that_does_not_exist_is_not_a_date(label):
    parsed, _ = parse_dates(pd.Series([label]))
    assert parsed.isna().all()


def test_a_week_that_does_not_exist_is_skipped_like_any_other_unreadable_date():
    weeks = pd.date_range("2020-01-06", "2021-12-27", freq="W-MON")  # 2020-W02 to 2021-W52, with 2020-W53
    parsed = parse_sales_csv(_sales_csv([*weeks.strftime("%G-W%V"), "2021-W53"]))
    assert pd.Timestamp("2020-12-28") in set(parsed.frame["date"])
    assert list(parsed.frame["date"]) == list(weeks)
    assert parsed.rejected_rows == 1
    assert parsed.warnings == ["1 row(s) skipped because the date could not be parsed."]


def test_a_file_that_mixes_week_labels_and_dates_reads_both():
    # An export that labels the first year by week and the second by the Monday of each week.
    written = [*WEEKS[:52].strftime("%G-W%V"), *WEEKS[52:].strftime("%Y-%m-%d")]
    parsed = parse_sales_csv(_sales_csv(written))
    assert list(parsed.frame["date"]) == list(WEEKS)
    assert parsed.rejected_rows == 0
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


def _refusal(data: bytes, preprocessor=None) -> str:
    with pytest.raises(CsvValidationError) as refused:
        parse_sales_csv(data, preprocessor)
    return str(refused.value)


def _twelve_months(row) -> bytes:
    return "".join(row(i, month) + "\n" for i, month in enumerate(pd.date_range("2024-01-01", periods=12, freq="MS")))


def test_units_with_text_after_the_number_name_the_column():
    message = _refusal(
        b"Date,Product,Units Sold\n" + _twelve_months(lambda i, m: f"{m:%Y-%m-%d},Mug,{i + 3} pcs").encode()
    )
    assert message == (
        "The 'Units Sold' column was found, but too many of its values are not numbers, such as '3 pcs', '4 pcs' and "
        "'5 pcs'. Keep only the number of units in each cell, for example 12 rather than 12 pcs, and upload the file "
        "again."
    )


def test_dates_written_as_excel_serial_numbers_name_the_column():
    # Excel holds 1 January 2024 as 45292 and writes the number when the cell is not shown as a date.
    message = _refusal(b"Date,Product,Units Sold\n" + _twelve_months(lambda i, m: f"{45292 + 31 * i},Mug,{i}").encode())
    assert message == (
        "The 'Date' column was found, but too many of its values are not dates, such as '45292', '45323' and '45354'. "
        "Numbers like these are dates as Excel stores them: format the column as dates in Excel, save the file and "
        "upload it again."
    )


def test_dates_in_a_format_that_cannot_be_read_name_the_column():
    message = _refusal(b"Order Date,Units\n" + _twelve_months(lambda i, m: f"the {m:%d} of {m:%B},{i}").encode())
    assert message.startswith(
        "The 'Order Date' column was found, but too many of its values are not dates, such as 'the 01 of January', "
    )
    assert message.endswith(
        "Write the dates in a format such as 2024-03-31, 03/31/2024 or 31.03.2024 and upload the file again."
    )


@pytest.mark.parametrize("with_gpt", [False, True])
def test_a_price_is_not_taken_for_units_written_with_text(with_gpt, hashing_preprocessor):
    rows = _twelve_months(lambda i, m: f"{m:%Y-%m-%d},Mug,{i + 3} pcs,4.99")
    message = _refusal(f"Date,Product,Units Sold,Price\n{rows}".encode(), hashing_preprocessor if with_gpt else None)
    assert message.startswith("The 'Units Sold' column was found, but too many of its values are not numbers")


def test_both_columns_with_unreadable_values_are_named_without_asking_to_rename_them():
    message = _refusal(b"Order Date,Qty\n" + _twelve_months(lambda i, m: f"{45292 + 31 * i},{i + 2} pcs").encode())
    assert "The 'Order Date' column was found" in message and "such as '45292'" in message
    assert "The 'Qty' column was found" in message and "such as '2 pcs'" in message
    assert "Rename" not in message and "column mapping" not in message


def test_a_missing_units_column_next_to_an_unreadable_date_column_is_still_asked_for():
    message = _refusal(b"Date,Product\n" + _twelve_months(lambda i, m: f"the {m:%d} of {m:%B},Mug").encode())
    assert message.startswith("The 'Date' column was found, but too many of its values are not dates")
    assert message.endswith(
        "Could not find a units sold / quantity column. Columns found: Date, Product. Rename the columns "
        "(e.g. 'Units Sold') or provide an explicit column mapping."
    )


@pytest.mark.parametrize(
    "header,row,mapping",
    [
        (
            "Date,Item,Unit,Ordered",
            lambda i, m: f"{m:%Y-%m-%d},Mug,EA,{i + 3}",
            {"units": "Ordered"},
        ),  # unit of measure
        ("Date,Item,Unit,Ordered", lambda i, m: f"{m:%Y-%m-%d},Mug,CS12,{i + 3}", {"units": "Ordered"}),
        ("Day,When,Units", lambda i, m: f"{i + 1},{m:%Y-%m-%d},{i + 3}", {"date": "When"}),  # "Day" holds numbers
    ],
)
def test_columns_named_like_a_field_with_other_contents_do_not_stop_the_field_being_found(header, row, mapping):
    parsed = parse_sales_csv(f"{header}\n{_twelve_months(row)}".encode())
    assert mapping.items() <= parsed.column_mapping.items()


@pytest.mark.parametrize(
    "header,row,not_taken",
    [
        ("Date,Item,Unit Price", lambda i, m: f"{m:%Y-%m-%d},Mug,4.99", "'Unit Price' was"),
        ("Date,Item,UnitPrice", lambda i, m: f"{m:%Y-%m-%d},Mug,4.99", "'UnitPrice' was"),
        ("Date,Store,Item", lambda i, m: f"{m:%Y-%m-%d},{101 + i % 3},Mug", "'Store' was"),
        ("Order Date,Year,Item", lambda i, m: f"{m:%Y-%m-%d},{m.year},Mug", "'Year' was"),
        ("Order Date,Week,Product", lambda i, m: f"{m:%Y-%m-%d},{m.isocalendar()[1]},Mug", "'Week' was"),
        ("Date,Item,Sales Week", lambda i, m: f"{m:%Y-%m-%d},Mug,{m.isocalendar()[1]}", "'Sales Week' was"),
        ("Date,Store ID,Unit Cost", lambda i, m: f"{m:%Y-%m-%d},{7 + i % 2},2.50", "'Store ID' and 'Unit Cost' were"),
    ],
)
@pytest.mark.parametrize("with_gpt", [False, True])
def test_a_price_year_week_or_store_number_is_never_read_as_the_units(
    header, row, not_taken, with_gpt, hashing_preprocessor
):
    message = _refusal(f"{header}\n{_twelve_months(row)}".encode(), hashing_preprocessor if with_gpt else None)
    assert message.startswith(
        f"Could not find a units sold / quantity column. Columns found: {header.replace(',', ', ')}."
    )
    if not with_gpt:  # the language-model pass may give such a column to the revenue, and then it is not listed
        assert f"{not_taken} not taken for the units sold, because" in message


def test_columns_already_explained_are_not_listed_as_passed_over_for_the_units():
    # The serial-number dates are named for the date field and the amount is the revenue: neither is listed again.
    message = _refusal(
        b"Date,Amount,Store\n" + _twelve_months(lambda i, m: f"{45292 + 31 * i},{9 + i},{101 + i % 3}").encode()
    )
    assert message.startswith("The 'Date' column was found, but too many of its values are not dates")
    assert " 'Store' was not taken for the units sold, because its name says it holds something else. " in message
    assert "'Date' was not" not in message and "'Amount' was not" not in message


@pytest.mark.parametrize(
    "header,row,units",
    [
        ("Date,Store,Item,Shipped", lambda i, m: f"{m:%Y-%m-%d},{101 + i % 3},Mug,{40 + i}", "Shipped"),
        ("Date,Item,Qty,Unit Price", lambda i, m: f"{m:%Y-%m-%d},Mug,{40 + i},4.99", "Qty"),
        ("Month,Week Qty", lambda i, m: f"{m:%Y-%m-%d},{40 + i}", "Week Qty"),
        ("Date,Item,Store Sales", lambda i, m: f"{m:%Y-%m-%d},Mug,{40 + i}", "Store Sales"),
        ("When,How Many,Label", lambda i, m: f"{m:%Y-%m-%d},{40 + i},a", "How Many"),
        ("Date,Item,Unit,Ordered", lambda i, m: f"{m:%Y-%m-%d},Mug,EA,{40 + i}", "Ordered"),
    ],
)
def test_units_columns_with_unusual_names_are_still_read(header, row, units):
    parsed = parse_sales_csv(f"{header}\n{_twelve_months(row)}".encode())
    assert parsed.column_mapping["units"] == units
    assert parsed.frame["units"].tolist() == [40 + i for i in range(12)]


@pytest.mark.parametrize(
    "header,row,mapping",
    [
        ("Quarter,Units", lambda i, m: f"{m:%Y-%m-%d},{40 + i}", {"date": "Quarter", "units": "Units"}),
        ("When,How Many,Label", lambda i, m: f"{m:%Y-%m-%d},{40 + i},a", {"date": "When", "units": "How Many"}),
        ("Day,When,Units", lambda i, m: f"{i + 1},{m:%Y-%m-%d},{40 + i}", {"date": "When", "units": "Units"}),
        (
            "Date,Store,Item,Shipped",
            lambda i, m: f"{m:%Y-%m-%d},{101 + i % 3},Mug,{40 + i}",
            {"date": "Date", "units": "Shipped"},
        ),
    ],
)
@pytest.mark.parametrize("with_gpt", [False, True])
def test_the_language_model_does_not_give_the_only_date_or_units_column_to_a_text_field(
    header, row, mapping, with_gpt, hashing_preprocessor
):
    # The language-model pass matches headers by meaning, whatever the column holds, and "Quarter", "When" or "Shipped"
    # may sound like a category: the only column that can be the date or the units must be left for them.
    parsed = parse_sales_csv(f"{header}\n{_twelve_months(row)}".encode(), hashing_preprocessor if with_gpt else None)
    assert mapping.items() <= parsed.column_mapping.items()
    assert parsed.frame["units"].tolist() == [40 + i for i in range(12)]


@pytest.mark.parametrize(
    "header,row,left_out",
    [
        ("Date,Store,Item,Units", lambda i, m: f"{m:%Y-%m-%d},{101 + i % 3},Mug,{40 + i}", "Store"),
        ("Date,StoreID,Item,Units", lambda i, m: f"{m:%Y-%m-%d},{101 + i % 3},Mug,{40 + i}", "StoreID"),
        ("Date,Branch,Item,Qty", lambda i, m: f"{m:%Y-%m-%d},North,Mug,{40 + i}", "Branch"),
        ("Date,Region,Item,Qty", lambda i, m: f"{m:%Y-%m-%d},North,Mug,{40 + i}", "Region"),
        ("Date,Week,Item,Units", lambda i, m: f"{m:%Y-%m-%d},{m.isocalendar()[1]},Mug,{40 + i}", "Week"),
        ("Date,Weekday,Item,Units", lambda i, m: f"{m:%Y-%m-%d},{m:%a},Mug,{40 + i}", "Weekday"),
        ("Order Date,Year,Product,Units", lambda i, m: f"{m:%Y-%m-%d},{m.year},Mug,{40 + i}", "Year"),
        ("Date,Supplier Name,Item,Qty", lambda i, m: f"{m:%Y-%m-%d},Acme,Mug,{40 + i}", "Supplier Name"),
    ],
)
@pytest.mark.parametrize("with_gpt", [False, True])
def test_a_store_week_or_supplier_column_is_not_read_as_a_field(header, row, left_out, with_gpt, hashing_preprocessor):
    # The language model gives every header to the field it is closest to, and a store or week number read as the
    # category would train one model per store or per week.
    parsed = parse_sales_csv(f"{header}\n{_twelve_months(row)}".encode(), hashing_preprocessor if with_gpt else None)
    assert left_out not in parsed.column_mapping.values()
    assert parsed.frame["units"].tolist() == [40 + i for i in range(12)]


@pytest.mark.parametrize("header", ["Dept", "Product Group", "Division", "Store Category"])
def test_category_headers_are_still_read_with_gpt(header, hashing_preprocessor):
    rows = _twelve_months(lambda i, m: f"{m:%Y-%m-%d},Mug,Kitchen,{40 + i}")
    parsed = parse_sales_csv(f"Date,Item,{header},Units\n{rows}".encode(), hashing_preprocessor)
    assert parsed.column_mapping["category"] == header


def test_gpt2_leaves_store_and_week_columns_out(gpt2_preprocessor):
    rows = _twelve_months(lambda i, m: f"{m:%Y-%m-%d},{101 + i % 3},{m.isocalendar()[1]},Mug,{40 + i}")
    parsed = parse_sales_csv(f"Date,Store,Week,Item,Units\n{rows}".encode(), gpt2_preprocessor)
    assert parsed.column_mapping == {"date": "Date", "units": "Units", "product": "Item"}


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
        (b"Date,Units\nnot-a-date,abc\nfoo,bar\n", "The 'Date' column was found, but too many of its values are not"),
    ],
)
def test_invalid_files(data, message):
    with pytest.raises(CsvValidationError, match=message):
        parse_sales_csv(data)


def _excel_unicode_text(encoding: str) -> bytes:
    """A file as Excel's "Unicode Text" option saves it: a byte order mark, tabs and Windows line endings."""
    rows = ["Date\tProduct\tQuantité", "2024-01-31\tCafé crème\t1250", "2024-02-29\tZürich mug\t980", ""]
    return "\ufeff".encode(encoding) + "\r\n".join(rows).encode(encoding)


@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be"])
def test_excel_unicode_text_is_read_in_both_byte_orders(encoding):
    parsed = parse_sales_csv(_excel_unicode_text(encoding))
    assert parsed.encoding == encoding
    assert parsed.delimiter == "\t"
    assert parsed.column_mapping["units"] == "Quantité"
    assert parsed.frame["units"].tolist() == [1250.0, 980.0]
    assert parsed.frame["product"].tolist() == ["Café crème", "Zürich mug"]
    assert parsed.rejected_rows == 0


@pytest.mark.parametrize(
    "data",
    [
        b"\xff\xfe" + b"\x00\x00\x00\x00" * 20,  # a byte order mark followed by zero bytes
        b"\xff\xfe\x00\x00" + "Date\tUnits\n".encode("utf-32-le"),  # UTF-32, which Excel does not save
        "\ufeffDate\tUnits\n2024-01-01\t5\n".encode("utf-16-le") + b"\x00",  # cut off in the middle of a character
        b"\xff\xfe" + "Date,Units\n2024-01-01,5\n".encode("utf-16-le") + b"\x00\xd8",  # a broken surrogate pair
    ],
)
def test_binary_files_are_still_refused(data):
    with pytest.raises(CsvValidationError, match="binary file"):
        parse_sales_csv(data)


def test_utf16_file_with_only_a_byte_order_mark_is_empty():
    with pytest.raises(CsvValidationError, match="empty"):
        parse_sales_csv("\ufeff \r\n".encode("utf-16-le"))


def test_negative_units_and_future_rows_warned():
    data = b"Date,Units\n2024-01-01,10\n2024-01-02,-2\n2999-01-01,5\n"
    parsed = parse_sales_csv(data)
    assert len(parsed.frame) == 2
    assert any("negative units" in w for w in parsed.warnings)
    assert any("future" in w for w in parsed.warnings)


def _daily_csv(days, typos: dict[int, str]) -> bytes:
    rows = [f"{d:%Y-%m-%d},{100 + i % 7}" for i, d in enumerate(days)]
    for position, date in typos.items():
        rows[position] = f"{date},{100 + position % 7}"
    return ("Date,Units\n" + "\n".join(rows) + "\n").encode()


def test_rows_dated_after_today_are_skipped_and_named():
    today = pd.Timestamp.today().normalize()
    days = pd.date_range(today - pd.Timedelta(days=99), today, freq="D")
    soon, later = today + pd.Timedelta(days=20), today + pd.DateOffset(years=2)
    ahead = [soon, soon + pd.Timedelta(days=1), later]
    data = _daily_csv(days.append(pd.DatetimeIndex(ahead)), {})

    parsed = parse_sales_csv(data)
    assert parsed.frame["date"].max() == today  # sales dated today are kept
    assert len(parsed.frame) == len(days)
    assert parsed.rejected_rows == 3
    (warning,) = [w for w in parsed.warnings if "in the future" in w]
    first = len(days) + 2  # the header is line 1
    assert warning.startswith(f"3 row(s) skipped because they are dated in the future, after today ({today.day} ")
    assert f"{soon:%Y-%m-%d} (line {first}), " in warning
    assert f"{later:%Y-%m-%d} (line {first + 2})" in warning


def test_a_few_weeks_ahead_is_not_taken_for_sales_in_a_monthly_file():
    this_month = pd.Timestamp.today().normalize().replace(day=1)
    months = pd.date_range(end=this_month - pd.DateOffset(months=1), periods=24, freq="MS")
    months = months.append(pd.DatetimeIndex([this_month + pd.DateOffset(months=2)]))  # a planned order
    parsed = parse_sales_csv(_daily_csv(months, {}))
    assert parsed.frame["date"].max() == this_month - pd.DateOffset(months=1)
    assert parsed.rejected_rows == 1
    assert [w for w in parsed.warnings if f"{months[-1]:%Y-%m-%d} (line 26)" in w]


def test_a_file_dated_only_in_the_future_is_refused():
    start = pd.Timestamp.today().normalize() + pd.Timedelta(days=1)
    with pytest.raises(CsvValidationError, match="every row is dated in the future, after today"):
        parse_sales_csv(_daily_csv(pd.date_range(start, periods=30, freq="D"), {}))


DAYS = pd.date_range("2022-01-01", "2024-12-31", freq="D")


def _months_in(first: str, last: str, calendar_months: list[int]) -> pd.DatetimeIndex:
    """The first day of each month from *first* to *last* that falls in one of *calendar_months*."""
    months = pd.date_range(first, last, freq="MS")
    return months[months.month.isin(calendar_months)]


def test_a_mistyped_year_is_skipped_and_named():
    parsed = parse_sales_csv(_daily_csv(DAYS, {400: "1924-02-05"}))
    assert parsed.frame["date"].min() == pd.Timestamp("2022-01-01")
    assert len(parsed.frame) == len(DAYS) - 1
    assert parsed.rejected_rows == 1
    assert [w for w in parsed.warnings if w.startswith("1 row(s) skipped") and "1924-02-05 (line 402)" in w]


def test_several_mistyped_years_are_skipped():
    daily = parse_sales_csv(_daily_csv(DAYS, {10: "1924-01-11", 11: "1924-01-12", 12: "1924-01-13", 900: "2002-06-19"}))
    assert daily.frame["date"].min() == pd.Timestamp("2022-01-01")
    assert daily.rejected_rows == 4
    assert [w for w in daily.warnings if w.startswith("4 row(s) skipped") and "2002-06-19 (line 902)" in w]

    months = pd.date_range("2022-01-01", periods=36, freq="MS").strftime("%Y-%m-%d").tolist()
    months[5], months[20] = "1922-06-01", "2012-09-01"
    monthly = parse_sales_csv(_sales_csv(months))
    assert monthly.frame["date"].min() == pd.Timestamp("2022-01-01")
    assert monthly.frame["date"].max() == pd.Timestamp("2024-12-01")
    assert monthly.rejected_rows == 2


@pytest.mark.parametrize(
    "months",
    [
        pd.date_range("2005-01-01", "2024-12-01", freq="MS"),  # twenty years without a break
        pd.date_range("2005-01-01", "2009-12-01", freq="MS").append(pd.date_range("2012-01-01", periods=60, freq="MS")),
        _months_in("2005-01-01", "2024-12-01", [6, 7, 8]),  # summers only
    ],
)
def test_long_genuine_histories_are_kept(months):
    parsed = parse_sales_csv(_sales_csv(months.strftime("%Y-%m-%d")))
    assert list(parsed.frame["date"]) == list(months)
    assert not [w for w in parsed.warnings if "far from" in w]


# A garden centre that sells from March to October and Christmas trees in December: closed in November, January and
# February, so its months without sales are real and come in stretches, but they are not a cadence.
GARDEN_CENTRE = _months_in("2020-03-01", "2024-12-01", [3, 4, 5, 6, 7, 8, 9, 10, 12])


def _empty_months_warning(parsed):
    found = [w for w in parsed.warnings if "have no rows at all" in w]
    assert len(found) <= 1
    return found[0] if found else None


def test_a_month_with_no_rows_between_others_is_named():
    parsed = parse_sales_csv(_daily_csv(DAYS[(DAYS.year != 2023) | (DAYS.month != 3)], {}))
    assert _empty_months_warning(parsed) == (
        "1 month(s) between the first and the last date have no rows at all, so they count as months with no sales: "
        "March 2023. If rows are missing from the file, add them and upload it again; if nothing was sold in that "
        "month, this warning can be ignored."
    )
    assert parsed.rejected_rows == 0

    monthly = parse_sales_csv(_sales_csv(MONTHS.delete(5).strftime("%Y-%m-%d")))  # one row per month, June missing
    assert "no sales: June 2023." in _empty_months_warning(monthly)


def test_several_months_with_no_rows_are_named_as_stretches():
    missing = ((DAYS >= "2022-11-01") & (DAYS < "2023-02-01")) | ((DAYS.year == 2023) & (DAYS.month == 6))
    warning = _empty_months_warning(parse_sales_csv(_daily_csv(DAYS[~missing], {})))
    assert warning.startswith("4 month(s) between the first and the last date have no rows at all")
    assert "no sales: November 2022 to January 2023 and June 2023. " in warning
    assert "if nothing was sold in those months" in warning

    warning = _empty_months_warning(parse_sales_csv(_sales_csv(GARDEN_CENTRE.strftime("%Y-%m-%d"))))
    assert warning.startswith("13 month(s) between")
    assert "no sales: November 2020, January to February 2021, November 2021, " in warning
    assert "November 2022 and 4 more. " in warning


def _monthly_csv_with(units: dict[int, str]) -> bytes:
    """One row per month of MONTHS, with the units of the rows at the given positions written as given."""
    rows = [f"{d:%Y-%m-%d},{units.get(i, 100 + i)}" for i, d in enumerate(MONTHS)]
    return ("Date,Units\n" + "\n".join(rows) + "\n").encode()


def _daily_csv_with(days, units: dict[int, str]) -> bytes:
    """One row per day, with the units of the rows at the given positions written as given."""
    rows = [f"{d:%Y-%m-%d},{units.get(i, 100 + i % 7)}" for i, d in enumerate(days)]
    return ("Date,Units\n" + "\n".join(rows) + "\n").encode()


def _unread_months_warning(parsed):
    found = [w for w in parsed.warnings if "none whose units could be read" in w]
    assert len(found) <= 1
    return found[0] if found else None


def test_a_month_whose_only_row_has_no_units_is_named_with_its_line():
    parsed = parse_sales_csv(_monthly_csv_with({5: ""}))  # June 2023, on line 7, has an empty units cell
    assert parsed.rejected_rows == 1
    assert (
        "1 row(s) skipped because units were missing, not numeric or impossibly large: an empty cell (line 7)."
        in parsed.warnings
    )
    assert _empty_months_warning(parsed) is None  # June has a row: it is not missing from the file
    assert _unread_months_warning(parsed) == (
        "1 month(s) have rows, but none whose units could be read, so they count as months with no sales: June 2023 "
        "(line 7). Fill in the units and upload the file again."
    )


def test_a_month_that_keeps_a_readable_row_is_not_named():
    days = DAYS[(DAYS >= "2023-01-01") & (DAYS < "2023-07-01")]
    parsed = parse_sales_csv(_daily_csv_with(days, {40: "n/a"}))
    assert parsed.rejected_rows == 1
    assert (
        "1 row(s) skipped because units were missing, not numeric or impossibly large: 'n/a' (line 42)."
        in parsed.warnings
    )
    assert _unread_months_warning(parsed) is None and _empty_months_warning(parsed) is None


def test_months_without_rows_and_months_without_readable_units_are_named_apart():
    rows = _monthly_csv_with({5: "n/a", 9: "-", 10: "?"}).decode().splitlines(keepends=True)
    del rows[3]  # March 2023 has no row at all
    parsed = parse_sales_csv("".join(rows).encode())
    assert parsed.rejected_rows == 3
    assert _empty_months_warning(parsed).startswith(
        "1 month(s) between the first and the last date have no rows at all, so they count as months with no sales: "
        "March 2023. "
    )
    assert _unread_months_warning(parsed).startswith(
        "3 month(s) have rows, but none whose units could be read, so they count as months with no sales: June 2023 "
        "(line 6), October 2023 (line 10) and November 2023 (line 11). "
    )


def test_a_month_of_daily_rows_without_readable_units_names_its_first_line():
    days = DAYS[(DAYS >= "2023-01-01") & (DAYS < "2023-07-01")]
    march = {i: "x" for i, d in enumerate(days) if d.month == 3}
    parsed = parse_sales_csv(_daily_csv_with(days, march))
    assert parsed.rejected_rows == 31
    assert (
        "impossibly large: 'x' (line 61), 'x' (line 62), 'x' (line 63), 'x' (line 64), 'x' (line 65) and 26 more."
        in (" ".join(parsed.warnings))
    )
    assert "months with no sales: March 2023 (line 61 and 30 more). " in _unread_months_warning(parsed)


def test_months_without_sales_in_one_category_only_do_not_warn():
    rows = [f"{d:%Y-%m-%d},Bread,Grocery,{100 + i % 7}" for i, d in enumerate(DAYS)]
    rows += [f"{d:%Y-%m-%d},Tinsel,Christmas,5" for d in DAYS if d.month == 12]  # sold in December only
    parsed = parse_sales_csv(("Date,Product,Category,Units\n" + "\n".join(rows) + "\n").encode())
    assert _empty_months_warning(parsed) is None


QUARTERS = pd.date_range("2019-01-01", "2024-10-01", freq="3MS")
ENDS_OF_QUARTERS = pd.date_range("2019-04-01", "2025-01-01", freq="3MS") - pd.Timedelta(days=1)


def test_a_file_with_one_row_per_quarter_is_refused():
    with pytest.raises(CsvValidationError) as refused:
        parse_sales_csv(_sales_csv(QUARTERS.strftime("%Y-%m-%d")))
    assert str(refused.value) == (
        "The file holds quarterly sales: its rows fall in one month out of every 3, from January 2019 to October 2024. "
        "Forecasts are made month by month, so the months in between would be trained on, and forecast, as months in "
        "which nothing was sold. Upload monthly, weekly or daily sales instead."
    )


@pytest.mark.parametrize(
    "dates,style,named",
    [
        (ENDS_OF_QUARTERS, "%m/%d/%Y", "quarterly sales"),  # dated on the last day of each quarter
        (QUARTERS.delete(9), "%Y-%m-%d", "quarterly sales"),  # a quarter missing is still a quarterly file
        (pd.date_range("2016-01-01", "2024-07-01", freq="6MS"), "%Y-%m-%d", "half-yearly sales"),
        (pd.date_range("2016-01-01", periods=9, freq="12MS") - pd.Timedelta(days=1), "%Y-%m-%d", "yearly sales"),
        (pd.date_range("2022-01-01", "2024-11-01", freq="2MS"), "%b %Y", "sales for one month out of every 2"),
    ],
)
def test_files_with_rows_only_every_few_months_are_refused(dates, style, named):
    with pytest.raises(CsvValidationError, match="Upload monthly, weekly or daily sales instead") as refused:
        parse_sales_csv(_sales_csv(dates.strftime(style)))
    assert f"The file holds {named}" in str(refused.value)


def test_a_quarterly_file_by_product_and_category_is_refused():
    rows = [
        f"{quarter:%Y-%m-%d},{product},{category},{units}"
        for quarter in QUARTERS
        for product, category, units in (("Bread", "Grocery", 900), ("Milk", "Dairy", 700), ("Soap", "Home", 300))
    ]
    with pytest.raises(CsvValidationError, match="quarterly sales"):
        parse_sales_csv(("Date,Product,Category,Units\n" + "\n".join(rows) + "\n").encode())


@pytest.mark.parametrize(
    "dates",
    [
        MONTHS.delete(5),  # one month missing
        MONTHS[:6].append(MONTHS[18:]),  # a year without sales in the middle
        GARDEN_CENTRE,  # closed for a few months every year
        pd.DatetimeIndex(["2024-01-01", "2024-04-01"]),  # two dates are too few to tell a cadence
    ],
)
def test_files_with_gaps_that_are_not_a_cadence_are_accepted(dates):
    parsed = parse_sales_csv(_sales_csv(dates.strftime("%Y-%m-%d")))
    assert list(parsed.frame["date"]) == list(dates)


def test_a_category_sold_once_a_quarter_in_a_monthly_file_is_accepted():
    rows = [f"{month:%Y-%m-%d},Bread,Grocery,{900 + i}" for i, month in enumerate(MONTHS)]
    rows += [f"{quarter:%Y-%m-%d},Garden furniture,Outdoor,40" for quarter in MONTHS[::3]]
    parsed = parse_sales_csv(("Date,Product,Category,Units\n" + "\n".join(rows) + "\n").encode())
    assert parsed.rejected_rows == 0
    assert set(parsed.frame["category"]) == {"Grocery", "Outdoor"}


def test_duplicate_and_blank_headers_are_made_unique():
    frame = read_csv_bytes(b"Date,Units,Units,\n2024-01-01,1,2,x\n").frame
    assert len(set(frame.columns)) == 4
    assert list(frame.columns)[:2] == ["Date", "Units"]


@pytest.mark.parametrize("position", [0, 1, 2])
def test_unquoted_comma_in_a_note_keeps_the_row(position):
    rows = ["2024-01-01,5,ok", "2024-01-02,7,ok"]
    rows.insert(position, "2024-01-03,6,big sale, 20% off")
    parsed = parse_sales_csv(("Date,Units,Notes\n" + "\n".join(rows) + "\n").encode())
    assert parsed.rejected_rows == 0
    assert parsed.frame["units"].sum() == 18
    assert "big sale, 20% off" in set(parsed.frame["note"])


def test_unquoted_thousands_separator_is_put_back_together():
    parsed = parse_sales_csv(b"Date,Units\n2024-01-01,950\n2024-01-02,1,250\n2024-01-03,980\n")
    assert list(parsed.frame["units"]) == [950, 1250, 980]


def test_rows_that_could_be_read_in_several_ways_are_skipped_and_counted():
    # "Shirt, blue" could belong to the product, or "blue" to the category: guessing would corrupt the data.
    data = b"Date,Product,Category,Units\n2024-01-01,Shoe,Footwear,5\n2024-01-02,Shirt, blue,Apparel,6\n"
    parsed = parse_sales_csv(data)
    assert parsed.total_rows == 2
    assert parsed.rejected_rows == 1
    assert [
        w for w in parsed.warnings if "1 row(s) skipped" in w and "more values than the header" in w and "line 3" in w
    ]


def test_trailing_delimiters_do_not_shift_the_columns():
    parsed = parse_sales_csv(b"Date,Units\n2024-01-01,5,\n2024-01-02,6,,\n")
    assert list(parsed.frame["units"]) == [5, 6]
    assert parsed.warnings == []


def test_short_rows_leave_the_missing_fields_empty():
    parsed = parse_sales_csv(b"Date,Units,Product\n2024-01-01,5\n2024-01-02,6,Shoe\n")
    assert parsed.frame["product"].isna().tolist() == [True, False]
    assert parsed.rejected_rows == 0


def test_file_whose_rows_never_match_the_header_is_explained():
    with pytest.raises(CsvValidationError, match="more values than the header"):
        parse_sales_csv(b"Date,Units\n2024-01-01,a,b,5\n2024-01-02,c,d,6\n")


def test_unclosed_quote_names_the_line():
    with pytest.raises(CsvValidationError, match="line 3"):
        parse_sales_csv(b'Date,Units,Notes\n2024-01-01,5,ok\n2024-01-02,6,"open' + b"x" * 140_000)


def test_sniff_delimiter_tab_and_pipe():
    assert sniff_delimiter("a\tb\n1\t2\n") == "\t"
    assert sniff_delimiter("a|b\n1|2\n") == "|"


@pytest.mark.parametrize(
    "text",
    [
        "a\nb\n",
        "y\n" * 19 + "x" * (65_536 - 39) + "\r\n" + "z\n" * 5,  # the twentieth line break straddles the first piece
        "x" * 65_535 + "\r\n" + "y\r" * 30,
        "x" * 70_000 + "\n" + "y\n" * 5,  # fewer lines than asked for, longer than one piece
        ("z" * 5_000 + "\u2028") * 30,
    ],
)
def test_first_lines_are_those_of_the_whole_text(text):
    assert _first_lines(text, 20) == text.splitlines()[:20]


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_rows_are_read_the_same_with_any_line_break(newline):
    text = newline.join(["Date,Units,Notes", '2024-01-01,5,"two', 'lines"', "2024-01-02,6,ok", ""])
    table = read_csv_bytes(text.encode())
    assert table.frame["Notes"].tolist() == ["two\nlines", "ok"]
    assert table.lines == [3, 4]


def test_a_repaired_row_keeps_its_place_and_line_number():
    table = read_csv_bytes(b"Date,Units,Notes\n2024-01-01,5,ok\n2024-01-02,6,big sale, 20% off\n2024-01-03,7,ok\n")
    assert table.frame["Notes"].tolist() == ["ok", "big sale, 20% off", "ok"]
    assert table.frame.index.tolist() == [0, 1, 2]
    assert table.lines == [2, 3, 4]


def test_a_large_file_is_read_without_a_copy_of_every_value(sample_csv):
    # The same dates, products and categories fill page after page of a sales file. Each is kept once, and the file is
    # decoded a piece at a time, so reading takes about 3.5 times the file's size. With a copy in every row, it took 13.
    tracemalloc.start()
    try:
        table = read_csv_bytes(sample_csv)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert len(table.frame) > 25_000
    assert peak < 6 * len(sample_csv)
