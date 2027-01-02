"""CSV parsing, schema detection and validation for uploaded sales files.

The ingest pipeline is deliberately tolerant of the messy exports retailers
produce (point-of-sale systems, ERPs, spreadsheets):

* Excel workbooks (.xlsx): the first sheet is read like a CSV file (see ``workbook``)
* encoding detection (UTF-8 with/without BOM, UTF-16 with BOM as Excel's "Unicode Text" saves it,
  Windows-1252, Latin-1)
* delimiter sniffing (``,`` ``;`` tab ``|``)
* header mapping to canonical fields via synonyms, fuzzy matching and the
  preprocessing language model (GPT-2 by default), verified against the column
  *contents*
* robust date parsing (ISO, US, European, month-only formats and ISO week labels)
* robust number parsing (currency symbols, thousands separators, European
  decimals, accounting-style negatives)
"""

from __future__ import annotations

import csv
import difflib
import io
import logging
import math
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from functools import cached_property, lru_cache

import numpy as np
import pandas as pd

from . import workbook
from .llm_preprocessor import LlmPreprocessor, normalize_text

log = logging.getLogger(__name__)


class CsvValidationError(ValueError):
    """Raised when an uploaded file cannot be turned into a sales dataset."""


@dataclass(frozen=True)
class FieldSpec:
    name: str
    required: bool
    kind: str  # "date" | "number" | "text"
    synonyms: tuple[str, ...]
    description: str
    # The usual names in German, French, Spanish, Italian and Dutch, without accents (see _header_text). They are
    # matched whole or word by word, never by likeness, so that "Month" is not taken for "monto" (Spanish: amount).
    translations: tuple[str, ...] = ()


FIELD_SPECS: dict[str, FieldSpec] = {
    "date": FieldSpec(
        "date",
        True,
        "date",
        (
            "date",
            "order date",
            "sale date",
            "sales date",
            "transaction date",
            "txn date",
            "invoice date",
            "day",
            "period",
            "month",
            "week",
            "ds",
            "timestamp",
            "order day",
            "posting date",
            "business date",
        ),
        "calendar date of the sale order or transaction",
        translations=(
            "datum",
            "belegdatum",
            "verkaufsdatum",
            "buchungsdatum",
            "rechnungsdatum",
            "monat",
            "woche",
            "kalenderwoche",
            "zeitraum",
            "date de vente",
            "date vente",
            "date facture",
            "mois",
            "semaine",
            "jour",
            "fecha",
            "fecha de venta",
            "fecha venta",
            "fecha factura",
            "mes",
            "semana",
            "dia",
            "periodo",
            "data",
            "data vendita",
            "data di vendita",
            "data fattura",
            "mese",
            "settimana",
            "giorno",
            "verkoopdatum",
            "factuurdatum",
            "boekdatum",
            "maand",
            "dag",
            "periode",
        ),
    ),
    "units": FieldSpec(
        "units",
        True,
        "number",
        (
            "units",
            "units sold",
            "unit sales",
            "qty",
            "quantity",
            "quantity sold",
            "qty sold",
            "sold",
            "sales units",
            "sales qty",
            "sales quantity",
            "volume",
            "demand",
            "items sold",
            "pieces",
            "y",
            "unit",
            "num sold",
            "count",
        ),
        "number of units or items sold quantity",
        translations=(
            "menge",
            "anzahl",
            "stueck",
            "stueckzahl",
            "verkaufte menge",
            "verkaufsmenge",
            "absatz",
            "absatzmenge",
            "einheiten",
            "quantite",
            "quantite vendue",
            "qte",
            "qte vendue",
            "unites",
            "unites vendues",
            "cantidad",
            "cantidad vendida",
            "unidades",
            "unidades vendidas",
            "piezas",
            "quantita",
            "quantita venduta",
            "qta",
            "unita",
            "unita vendute",
            "pezzi",
            "pezzi venduti",
            "aantal",
            "aantal verkocht",
            "verkocht aantal",
            "hoeveelheid",
            "stuks",
            "eenheden",
            "verkochte eenheden",
        ),
    ),
    "revenue": FieldSpec(
        "revenue",
        False,
        "number",
        (
            "revenue",
            "sales amount",
            "amount",
            "total",
            "total sales",
            "net sales",
            "gross sales",
            "turnover",
            "sales value",
            "value",
            "sales revenue",
            "line total",
            "total price",
            "income",
            "sales usd",
        ),
        "total money amount revenue of the sale",
        translations=(
            "umsatz",
            "nettoumsatz",
            "bruttoumsatz",
            "umsatz netto",
            "umsatz brutto",
            "erloes",
            "erloese",
            "betrag",
            "gesamtbetrag",
            "chiffre d affaires",
            "montant",
            "montant total",
            "montant ht",
            "montant ttc",
            "recette",
            "recettes",
            "importe",
            "importe total",
            "facturacion",
            "ingresos",
            "monto",
            "fatturato",
            "importo",
            "ricavi",
            "incasso",
            "omzet",
            "bedrag",
            "opbrengst",
            "totaalbedrag",
        ),
    ),
    "product": FieldSpec(
        "product",
        False,
        "text",
        (
            "product",
            "product name",
            "item",
            "item name",
            "sku",
            "article",
            "product id",
            "item description",
            "description",
            "product description",
            "item code",
            "product code",
            "style",
        ),
        "name or code of the product item sold",
        translations=(
            "artikel",
            "artikelname",
            "artikelbezeichnung",
            "bezeichnung",
            "produkt",
            "produktname",
            "produit",
            "nom du produit",
            "designation",
            "libelle",
            "producto",
            "nombre del producto",
            "articulo",
            "descripcion",
            "prodotto",
            "nome prodotto",
            "articolo",
            "descrizione",
            "productnaam",
            "artikelnaam",
            "omschrijving",
        ),
    ),
    "category": FieldSpec(
        "category",
        False,
        "text",
        (
            "category",
            "product category",
            "department",
            "dept",
            "class",
            "product group",
            "group",
            "segment",
            "family",
            "product line",
            "category name",
            "division",
            "type",
        ),
        "product category or department",
        translations=(
            "kategorie",
            "warengruppe",
            "produktgruppe",
            "artikelgruppe",
            "sortiment",
            "abteilung",
            "categorie",
            "categorie de produit",
            "famille",
            "famille de produits",
            "categoria",
            "categoria de producto",
            "familia",
            "departamento",
            "seccion",
            "categoria prodotto",
            "famiglia",
            "reparto",
            "gruppo merceologico",
            "productgroep",
            "artikelgroep",
            "afdeling",
            "assortiment",
            "productcategorie",
        ),
    ),
    "notes": FieldSpec(
        "notes",
        False,
        "text",
        (
            "notes",
            "note",
            "comment",
            "comments",
            "remarks",
            "store notes",
            "event",
            "events",
            "promotion",
            "promo",
            "memo",
            "description of event",
            "annotation",
            "store comment",
        ),
        "free text comment about promotions events or problems",
        translations=(
            "notiz",
            "notizen",
            "bemerkung",
            "bemerkungen",
            "kommentar",
            "kommentare",
            "hinweis",
            "remarque",
            "remarques",
            "commentaire",
            "commentaires",
            "evenement",
            "nota",
            "notas",
            "comentario",
            "comentarios",
            "observaciones",
            "promocion",
            "evento",
            "eventos",
            "commento",
            "commenti",
            "osservazioni",
            "promozione",
            "opmerking",
            "opmerkingen",
            "notitie",
            "notities",
            "commentaar",
            "promotie",
        ),
    ),
}

# "sales" alone is ambiguous: it is used for units when no explicit units column exists.
AMBIGUOUS_UNITS_HEADERS = ("sales", "total sales", "net sales", "verkauf", "ventes", "ventas", "vendite", "verkoop")

# Letters that do not come apart into a letter and an accent, and German's umlauts, written as German writes them
# without: "Stück" is "Stueck".
_UNACCENTED = str.maketrans(
    {"ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue", "ß": "ss", "ø": "o", "Ø": "O", "æ": "ae"}
    | {"Æ": "Ae", "œ": "oe", "Œ": "Oe", "ł": "l", "Ł": "L", "đ": "d", "Đ": "D"}
)


def _header_text(header: str) -> str:
    """A column name in plain lower-case words without accents, so that "Quantité" and "QUANTITE" read the same."""
    decomposed = unicodedata.normalize("NFKD", str(header).translate(_UNACCENTED))
    return normalize_text("".join(ch for ch in decomposed if not unicodedata.combining(ch)))


# Words in a column's name that say it holds something other than the units sold, such as "Unit Price" or "Store".
# A price or cost is never the units. The others are, when the name also says it is a quantity, as "Week Qty" does, or
# ends in "sales", as "Store Sales" does ("Sales Week" holds week numbers).
_MONEY_WORDS = {
    *("price", "prices", "cost", "costs", "amount", "amounts"),
    *("preis", "preise", "kosten", "betrag", "prix", "cout", "couts", "montant", "precio", "precios", "coste"),
    *("costes", "importe", "monto", "prezzo", "prezzi", "costo", "costi", "importo", "prijs", "prijzen", "bedrag"),
}
# German and Dutch join words: "Stückpreis" and "Verkoopprijs" are prices.
_MONEY_ENDINGS = ("preis", "preise", "kosten", "betrag", "prijs", "prijzen")
# When, in German, French, Spanish, Italian and Dutch.
_PERIOD_WORDS = {
    *("datum", "fecha", "jour", "jours", "dia", "dias", "giorno", "giorni", "dag", "dagen"),
    *("woche", "wochen", "kalenderwoche", "kw", "semaine", "semaines", "semana", "semanas", "settimana", "settimane"),
    *("weken", "monat", "monate", "mois", "mes", "meses", "mese", "mesi", "maand", "maanden", "quartal"),
    *("trimestre", "trimestres", "kwartaal", "jahr", "jahre", "annee", "annees", "ano", "anos", "anno", "anni"),
    *("jaar", "jaren"),
}
# Shops and branches, in the same languages.
_STORE_WORDS = {
    *("filiale", "filialen", "laden", "geschaeft", "markt", "magasin", "magasins", "boutique", "tienda", "tiendas"),
    *("sucursal", "sucursales", "negozio", "negozi", "punto", "winkel", "winkels", "filiaal", "vestiging"),
}
_NOT_UNITS_WORDS = {
    *("date", "dates", "day", "days", "week", "weeks", "wk", "month", "months", "quarter", "quarters", "qtr"),
    *("year", "years", "yr", "store", "stores", "shop", "shops", "branch", "branches"),
    *("id", "ids", "code", "codes", "sku", "skus", "upc", "ean", "gtin", "barcode", "barcodes", "plu"),
    *_PERIOD_WORDS,
    *_STORE_WORDS,
}
_QUANTITY_WORDS = {
    *("units", "qty", "qtys", "quantity", "quantities", "sold", "pieces", "pcs", "volume", "demand"),
    *("menge", "anzahl", "stueck", "stueckzahl", "absatz", "absatzmenge", "verkaufsmenge", "einheiten", "verkauft"),
    *("verkaufte", "quantite", "quantites", "qte", "unites", "vendu", "vendue", "vendus", "vendues", "cantidad"),
    *("cantidades", "unidades", "piezas", "vendido", "vendida", "vendidos", "vendidas", "quantita", "qta", "unita"),
    *("pezzi", "venduto", "venduta", "venduti", "vendute", "aantal", "hoeveelheid", "stuks", "eenheden", "verkocht"),
    *("verkochte",),
}

# Words in a column's name that say where, when or with whom a sale was made, such as "Store", "Week No" or "Supplier
# Name": no field the app reads. The language model gives every header to the field whose description is closest, so
# it would read store or week numbers as the category, and one model would be trained per store or per week.
_ELSEWHERE_WORDS = {
    *("store", "stores", "shop", "shops", "branch", "branches", "outlet", "outlets", "location", "locations"),
    *("region", "regions", "territory", "territories", "country", "countries", "city", "cities"),
    *("day", "days", "weekday", "weekdays", "week", "weeks", "wk", "month", "months", "quarter", "quarters", "qtr"),
    *("year", "years", "yr", "fiscal"),
    *("supplier", "suppliers", "vendor", "vendors", "customer", "customers", "client", "clients"),
    *_PERIOD_WORDS,
    *_STORE_WORDS,
    *("gebiet", "regione", "regio", "land", "pays", "pais", "paese", "stadt", "ville", "ciudad", "citta", "stad"),
    *("lieferant", "lieferanten", "fournisseur", "fournisseurs", "proveedor", "proveedores", "fornitore"),
    *("fornitori", "leverancier", "leveranciers", "kunde", "kunden", "cliente", "clientes", "clienti", "klant"),
    *("klanten",),
}
_LABEL_WORDS = {"id", "ids", "no", "nr", "num", "number", "name", "code", "key", "nummer", "numero", "nom", "naam"}

DATE_FORMATS = (
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%m/%d/%Y",
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%m-%d-%Y",
    "%d.%m.%Y",
    "%m/%d/%y",
    "%d/%m/%y",
    "%d-%m-%y",
    "%m-%d-%y",
    "%d.%m.%y",
    "%Y%m%d",
    "%Y-%m",
    "%Y/%m",
    "%m/%Y",
    "%b %Y",
    "%B %Y",
    "%b-%Y",
    "%b-%y",
    "%d %b %Y",
    "%d %B %Y",
    "%b %d, %Y",
    "%B %d, %Y",
)

ENCODINGS = ("utf-8-sig", "cp1252", "latin-1")
# UTF-16 is recognised only by its byte order mark, which Excel's "Unicode Text" option writes (little-endian).
UTF16_BOMS = ((b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be"))
_BINARY = "The uploaded file looks like a binary file, not a CSV text file."


@dataclass
class ParsedSales:
    """Clean, typed sales rows plus metadata about how they were produced."""

    frame: pd.DataFrame  # columns: date, units, revenue, product, category, note
    column_mapping: dict[str, str]
    mapping_methods: dict[str, str]
    total_rows: int
    rejected_rows: int
    warnings: list[str] = field(default_factory=list)
    date_format: str | None = None
    delimiter: str | None = ","  # None for a workbook
    encoding: str | None = "utf-8"  # None for a workbook
    sheet: str | None = None  # the worksheet that was read, for a workbook


# --------------------------------------------------------------------------- reading


def decode_bytes(data: bytes) -> tuple[str, str]:
    """The text of an uploaded file and the encoding it was read with.

    A file that starts with a UTF-16 byte order mark is read as UTF-16 in that byte order, and refused if it does not
    decode to text. Any other file with zero bytes near the start is binary, such as an Excel workbook, and is refused.
    """
    for bom, encoding in UTF16_BOMS:
        if data.startswith(bom):
            try:
                text = data[len(bom) :].decode(encoding)
            except UnicodeDecodeError:
                raise CsvValidationError(_BINARY) from None
            if "\x00" in text:  # zero bytes after the mark, or UTF-32, which Excel does not save
                raise CsvValidationError(_BINARY)
            return text, encoding
    if b"\x00" in data[:4096]:
        raise CsvValidationError(_BINARY)
    for encoding in ENCODINGS:
        try:
            return data.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    raise CsvValidationError("Unable to decode the file. Please save it as UTF-8 CSV.")  # pragma: no cover


def _first_lines(text: str, count: int) -> list[str]:
    """``text.splitlines()[:count]``, without splitting the rest of a large file."""
    size = 1 << 16
    while True:
        lines = text[:size].splitlines()
        # With a line after them, the first *count* lines and their line breaks lie wholly inside the part split.
        if len(lines) > count or size >= len(text):
            return lines[:count]
        size *= 4


def sniff_delimiter(text: str) -> str:
    sample = "\n".join(_first_lines(text, 20))
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        counts = {d: sample.count(d) for d in (",", ";", "\t", "|")}
        best = max(counts, key=counts.get)
        return best if counts[best] else ","


@dataclass
class CsvTable:
    """The text cells of an uploaded file, before any value is interpreted."""

    frame: pd.DataFrame
    delimiter: str | None  # None for a workbook
    encoding: str | None  # None for a workbook
    dropped_lines: list[int] = field(default_factory=list)  # rows with too many values to place safely
    lines: list[int] = field(default_factory=list)  # the line in the file (row in the sheet) of each row of the frame
    sheet: str | None = None  # the worksheet that was read, for a workbook
    other_sheets: list[str] = field(default_factory=list)


def read_table(data: bytes) -> CsvTable:
    """The cells of an uploaded CSV file or Excel workbook."""
    return read_xlsx_bytes(data) if workbook.is_workbook(data) else read_csv_bytes(data)


def read_xlsx_bytes(data: bytes) -> CsvTable:
    """The cells of a workbook's first sheet. Its first row that is not empty is the header, as in a CSV file."""
    try:
        sheet = workbook.read_first_sheet(data)
    except workbook.WorkbookError as exc:
        raise CsvValidationError(str(exc)) from exc
    if not sheet.rows:
        raise CsvValidationError(
            f"The first sheet of the workbook, '{sheet.name}', is empty. Move the sheet with the sales to the front "
            "in Excel and upload the workbook again."
        )
    (_, header), *rows = sheet.rows
    if not rows:
        raise CsvValidationError(f"The sheet '{sheet.name}' has a header row but no data rows.")
    # Cells to the right of the header are kept in columns of their own instead of being dropped.
    width = max(len(cells) for _, cells in sheet.rows)
    columns = _dedupe_headers([cell.strip() for cell in header] + [""] * (width - len(header)))
    frame = pd.DataFrame([cells + [""] * (width - len(cells)) for _, cells in rows], columns=columns, dtype=str)
    return CsvTable(
        frame,
        delimiter=None,
        encoding=None,
        lines=[number for number, _ in rows],
        sheet=sheet.name,
        other_sheets=sheet.other_sheets,
    )


def read_csv_bytes(data: bytes) -> CsvTable:
    text, encoding = decode_bytes(data)
    if not text or text.isspace():
        raise CsvValidationError("The uploaded file is empty.")
    delimiter = sniff_delimiter(text)
    # The rows are read from the bytes a piece at a time, so the whole text is not held in memory while they are.
    del text
    with _text_stream(data, encoding) as stream:
        header, cells, lines, long_rows = _read_rows(stream, delimiter)
    columns = _dedupe_headers(header)
    if not lines and not long_rows:
        raise CsvValidationError("The CSV file has a header row but no data rows.")
    frame = pd.DataFrame(dict(enumerate(cells)), dtype=str)
    frame.columns = columns
    del cells
    dropped: list[int] = []
    if long_rows:
        repair = _RowRepair(frame, delimiter)
        repaired: list[NumberedRow] = []
        for line, row in long_rows:
            fixed = repair(row)
            if fixed is None:
                dropped.append(line)
            else:
                repaired.append((line, fixed))
        if not lines and not repaired:
            raise CsvValidationError(
                "Every row has more values than the header has columns. Put quotes around text that contains "
                f"'{delimiter}', or check that the header names every column."
            )
        if repaired:
            extra = pd.DataFrame([row for _, row in repaired], columns=columns, dtype=str)
            lines += [line for line, _ in repaired]
            order = np.argsort(lines, kind="stable")
            frame = pd.concat([frame, extra], ignore_index=True).take(order).reset_index(drop=True)
            lines = [lines[i] for i in order]
    return CsvTable(frame, delimiter, encoding, dropped, lines)


def _text_stream(data: bytes, encoding: str) -> io.TextIOWrapper:
    """The text of *data*, decoded as it is read, with ``\\r\\n`` and ``\\r`` read as ``\\n``."""
    buffer = io.BytesIO(data)  # shares the bytes instead of copying them
    buffer.seek(next((len(bom) for bom, name in UTF16_BOMS if name == encoding), 0))
    return io.TextIOWrapper(buffer, encoding=encoding, newline=None)


NumberedRow = tuple[int, list[str]]  # line number in the file, cells


def _read_rows(
    source: Iterable[str], delimiter: str
) -> tuple[list[str], list[list[str]], list[int], list[NumberedRow]]:
    """Split the file into its header, the cells of the rows that fit it by column, their line numbers, and the rows
    with too many values.

    A value that recurs, such as a date, product or category, is kept once and shared by the rows that hold it, which
    takes a fraction of the memory of a copy in every row.
    """
    reader = csv.reader(source, delimiter=delimiter, skipinitialspace=True)
    header: list[str] | None = None
    columns: list[list[str]] = []
    numbers: list[int] = []
    long_rows: list[NumberedRow] = []
    shared: dict[str, str] = {}
    try:
        for cells in reader:
            if not any(cell.strip() for cell in cells):
                continue
            if header is None:
                header = [cell.strip() for cell in cells]
                columns = [[] for _ in header]
                continue
            width = len(header)
            while len(cells) > width and not cells[-1].strip():
                cells.pop()  # spreadsheets often end every line with extra delimiters
            if len(cells) > width:
                long_rows.append((reader.line_num, cells))
                continue
            cells += [""] * (width - len(cells))
            for column, cell in zip(columns, cells, strict=True):
                column.append(shared.setdefault(cell, cell))
            numbers.append(reader.line_num)
    except csv.Error as exc:
        raise CsvValidationError(
            f"Could not read the CSV file at line {reader.line_num}: {exc}. Check for a quote that is never closed."
        ) from exc
    return header or [], columns, numbers, long_rows


class _RowRepair:
    """Puts a value that was split by an unquoted delimiter back together.

    A row is repaired only when exactly one column can take the extra parts and still leave a number in every
    number column and a date in every date column. Anything less certain is left out and reported.
    """

    def __init__(self, good_rows: pd.DataFrame, delimiter: str) -> None:
        self._delimiter = delimiter
        self._width = good_rows.shape[1]
        self._kinds = [self._kind(good_rows[column]) for column in good_rows.columns]

    @staticmethod
    def _kind(column: pd.Series) -> str:
        if numeric_parse_rate(column) >= 0.8:
            return "number"
        return "date" if date_parse_rate(column) >= 0.8 else "text"

    def __call__(self, cells: list[str]) -> list[str] | None:
        parts = len(cells) - self._width + 1
        candidates = []
        for i, kind in enumerate(self._kinds):
            joiner = self._delimiter if kind == "number" else f"{self._delimiter} "
            row = [*cells[:i], joiner.join(cells[i : i + parts]), *cells[i + parts :]]
            if all(self._fits(value, k) for value, k in zip(row, self._kinds, strict=True)):
                candidates.append(row)
        return candidates[0] if len(candidates) == 1 else None

    @staticmethod
    def _fits(value: str, kind: str) -> bool:
        if kind == "text" or not value.strip():
            return True
        return not np.isnan(_parse_number(value)) if kind == "number" else _is_date(value.strip())


@lru_cache(maxsize=10_000)
def _is_date(value: str) -> bool:
    # Only the listed formats count: free-form parsing would accept "2024-01-02, 6" as six o'clock.
    parsed, fmt = parse_dates(pd.Series([value]))
    return fmt in DATE_FORMATS and bool(parsed.notna().all())


def _dedupe_headers(headers: list[str]) -> list[str]:
    seen: dict[str, int] = {}
    result = []
    for i, header in enumerate(headers):
        header = header or f"column_{i + 1}"
        if header in seen:
            seen[header] += 1
            header = f"{header}_{seen[header]}"
        else:
            seen[header] = 0
        result.append(header)
    return result


# --------------------------------------------------------------------- value parsing

_CURRENCY_RE = re.compile(r"[\s$€£¥₹₽]|usd|eur|gbp", re.IGNORECASE)
_MISSING = {"na", "n/a", "nan", "null", "none", "-", "--"}
_EITHER = "either"  # 1.250 or 1,250: a decimal mark or a thousands separator
_INVALID = "invalid"  # 31.01.2024: a repeated mark that does not group thousands
# A billion billion: more than any real count of units or sum of money, and small enough that the totals of a whole
# file still fit the database's FLOAT columns (about 3.4e38 in MySQL).
LARGEST_NUMBER = 1e18


def _clean_number(raw: object) -> tuple[str, bool] | None:
    """The digits and separators of a number, and whether it is negative; ``None`` for an empty value."""
    if raw is None:
        return None
    value = str(raw).strip()
    if not value or value.lower() in _MISSING:
        return None
    negative = value.startswith("(") and value.endswith(")")
    value = _CURRENCY_RE.sub("", value.strip("()"))
    if value.endswith("-"):
        negative, value = True, value[:-1]
    return value, negative


def _groups_thousands(head: str, groups: list[str]) -> bool:
    """True for 1.234.567 and the Indian 12,34,567: three digits last, groups of two or three before."""
    *middle, last = groups
    return (
        head.isdigit()
        and len(head) <= 3
        and len(last) == 3
        and last.isdigit()
        and all(len(g) in (2, 3) and g.isdigit() for g in middle)
    )


def _decimal_mark(value: str) -> str | None:
    """The decimal mark a cleaned number shows by itself.

    ``"."`` or ``","`` when the value settles it, ``_EITHER`` for 1.250 or 1,250, ``_INVALID`` for a repeated mark that
    cannot group thousands, and ``None`` when the value has no separator.
    """
    if "," in value and "." in value:  # 1.234,56 or 1,234.56: the last mark is the decimal one
        return "," if value.rfind(",") > value.rfind(".") else "."
    mark = "," if "," in value else "." if "." in value else None
    if mark is None:
        return None
    other = "." if mark == "," else ","
    head, *groups = value.lstrip("+-").split(mark)
    if len(groups) > 1:  # 1.234.567: a mark that repeats can only separate thousands
        return other if _groups_thousands(head, groups) else _INVALID
    if len(groups[0]) == 3 and head.isdigit() and len(head) <= 3 and not head.startswith("0") and groups[0].isdigit():
        return _EITHER
    return mark  # 12.5, 0.750 and 1234.567 cannot be thousands


def _parse_number(raw: str, decimal: str = ".") -> float:
    """Read one number. *decimal* is the column's decimal mark, used only when the value could be read either way.

    Infinite values such as ``inf`` or ``1e400``, and numbers larger than ``LARGEST_NUMBER``, count as missing.
    """
    cleaned = _clean_number(raw)
    if cleaned is None:
        return np.nan
    value, negative = cleaned
    mark = _decimal_mark(value)
    if mark == _INVALID:
        return np.nan
    if mark == _EITHER:
        mark = decimal
    if mark is not None:
        value = value.replace("." if mark == "," else ",", "").replace(mark, ".")
    try:
        number = float(value)
    except ValueError:
        return np.nan
    if not math.isfinite(number) or abs(number) > LARGEST_NUMBER:
        return np.nan
    return -abs(number) if negative else number


def parse_numbers(series: pd.Series, decimal: str = ".") -> pd.Series:
    uniques = series.dropna().unique()
    lookup = {u: _parse_number(u, decimal) for u in uniques}
    return series.map(lookup).astype(float)


# Formats whose usual writers put a decimal point (US month-first) or a decimal comma (German day.month.year).
_DECIMAL_POINT_DATES = {"%m/%d/%Y", "%m-%d-%Y", "%m/%d/%y", "%m-%d-%y", "%b %d, %Y", "%B %d, %Y"}
_DECIMAL_COMMA_DATES = {"%d.%m.%Y", "%d.%m.%y"}


def _marks_shown(series: pd.Series) -> tuple[set[str], str | None]:
    """The decimal marks a column's values settle by themselves, and its first value that could be read either way."""
    shown: set[str] = set()
    either = None
    for raw in series.dropna().unique():
        cleaned = _clean_number(raw)
        mark = _decimal_mark(cleaned[0]) if cleaned else None
        if mark in (".", ","):
            shown.add(mark)
        elif mark == _EITHER and either is None:
            either = str(raw).strip()
    return shown, either


def decimal_marks(
    columns: dict[str, pd.Series], delimiter: str | None, date_format: str | None
) -> tuple[dict[str, str], list[str]]:
    """Choose the decimal mark of each number column, so 1.250 means the same throughout the column.

    The column's own values decide first, then the file's other number columns, then the delimiter (``;`` is used
    where the comma is the decimal mark) and the date style. When nothing settles it the decimal point is used and a
    warning explains the reading, but only if the column holds a value such as 1.250 that the choice changes.
    """
    shown = {name: _marks_shown(series) for name, series in columns.items()}
    hints = set()
    if delimiter in (",", ";"):
        hints.add("." if delimiter == "," else ",")
    if date_format in _DECIMAL_POINT_DATES:
        hints.add(".")
    elif date_format in _DECIMAL_COMMA_DATES:
        hints.add(",")
    chosen: dict[str, str] = {}
    warnings: list[str] = []
    for name, series in columns.items():
        own, example = shown[name]
        others = set().union(*(marks for other, (marks, _) in shown.items() if other != name))
        evidence = next((marks for marks in (own, others, hints) if len(marks) == 1), None)
        chosen[name] = next(iter(evidence)) if evidence else "."
        if evidence is None and example is not None:
            warnings.append(
                f"Numbers such as {example} in the '{series.name}' column could mean "
                f"{_parse_number(example, ','):g} or {_parse_number(example, '.'):g}. They were read with a decimal "
                f"point, so {example} is {_parse_number(example, '.'):g}. If that is wrong, save the numbers without "
                "thousands separators and upload the file again."
            )
    return chosen, warnings


def _other_day_order(fmt: str | None) -> str | None:
    """The same format with day and month swapped, or ``None`` when that is not a supported format."""
    if fmt is None:
        return None
    swapped = fmt.replace("%d", "%_").replace("%m", "%d").replace("%_", "%m")
    return swapped if swapped != fmt and swapped in DATE_FORMATS else None


def _readings(sample: pd.Series, fmt: str | None) -> tuple[pd.Series, pd.Series] | None:
    """Both readings of dates such as 01/02/2024, or ``None`` when the values themselves settle the day order."""
    other = _other_day_order(fmt)
    if other is None:
        return None
    first = pd.to_datetime(sample, format=fmt, errors="coerce")
    second = pd.to_datetime(sample, format=other, errors="coerce")
    if second.notna().sum() < first.notna().sum() or first.equals(second):
        return None
    return first, second


def _is_monthly(dates: pd.Series) -> bool:
    """True for the usual shape of a monthly export: several months, each dated on the first."""
    dates = dates.dropna()
    return bool((dates.dt.day == 1).all()) and dates.dt.to_period("M").nunique() > 1


def _settle_day_order(sample: pd.Series, fmt: str) -> str:
    """Choose between day-first and month-first when every value fits both.

    Read the wrong way, a monthly file dated on the first turns into the first twelve days of January, so the
    reading that gives whole months wins. Otherwise the order of ``DATE_FORMATS`` decides.
    """
    readings = _readings(sample, fmt)
    if readings is not None and _is_monthly(readings[1]) and not _is_monthly(readings[0]):
        return _other_day_order(fmt) or fmt
    return fmt


def day_order_warning(series: pd.Series, fmt: str | None) -> str | None:
    """Explain how dates were read when the file could also be read with day and month swapped."""
    written = series.astype(str).str.strip()
    dates = _date_part(written)
    first = (dates != "") & ~dates.duplicated()
    sample, shown = dates[first], written[first]
    readings = _readings(sample, fmt)
    if readings is None:
        return None
    chosen, other = readings
    position = int((chosen.notna() & other.notna() & (chosen != other)).to_numpy().argmax())
    example = chosen.iloc[position]
    order = "day/month/year" if fmt.index("%d") < fmt.index("%m") else "month/day/year"
    return (
        f"The dates fit both day/month/year and month/day/year. They were read as {order}, so "
        f"{shown.iloc[position]} is {example.day} {example:%B %Y}. If that is wrong, save the dates as "
        "YYYY-MM-DD and upload the file again."
    )


# A time of day after the date, such as 10:00, 10:00:00.000 or 10:00 PM, and any time zone after it, as web shops
# and payment systems write them: Z, UTC, GMT+1, +01:00 or +0100, or as tills and ERP systems name it: EST, CET or
# MESZ, two to five capital letters after a space. Sales are counted by day, as for a workbook, so the time is set
# aside before the date's format is chosen. Every date style is then read with or without a time, and day-first dates
# with one are settled like the same dates without it instead of falling to the free-form parser, which reads them
# month first. The zone is not converted, so each sale stays on the day written in the file: converting would move
# evening sales to another day, a year of European times mixes +01:00 and +02:00, which pandas cannot hold in one
# column, and a name such as IST or CST means different zones in different countries. Other text after the time,
# such as a note, is not a zone name, so the value stays unreadable instead of being cut short.
_TIME_AFTER_DATE = re.compile(
    r"(?:\s+|(?<=\d)T)\d{1,2}:\d\d(?::\d\d(?:[.,]\d+)?)?(?:\s*[ap]\.?m\.?)?"
    r"(?:\s*(?:z|(?:utc|gmt)(?:\s*[+-]\d{1,2}(?::?\d\d)?)?|[+-]\d\d(?::?\d\d)?)|\s+(?-i:[A-Z]{2,5}))?$",
    re.IGNORECASE,
)


# An ISO 8601 week, such as 2024-W05 or 2024W05, as retail systems that report by week label their rows. It is read as
# the Monday that starts the week, the way a file dated by its Mondays is, so the week counts in the month of its
# Monday: 2025-W01 starts on 30 December 2024. A week its year does not have, such as 2021-W53, is left as written, so it
# is skipped and counted like any other date that cannot be read.
_ISO_WEEK = re.compile(r"(\d{4})-?W(\d\d)", re.IGNORECASE)


def _week_monday(label: str) -> str:
    """The Monday of an ISO week label as YYYY-MM-DD, or the label as written when its year has no such week."""
    match = _ISO_WEEK.fullmatch(label)
    try:
        return date.fromisocalendar(int(match[1]), int(match[2]), 1).isoformat()
    except ValueError:
        return label


def _date_part(values: pd.Series) -> pd.Series:
    """The values as dates are read, worked out once for each distinct value.

    The time of day after the date is set aside, and an ISO week label is replaced by the Monday that starts the week.
    """
    distinct = pd.Series(values.unique(), dtype=object)
    stripped = distinct.str.replace(_TIME_AFTER_DATE, "", regex=True)
    weeks = stripped.str.fullmatch(_ISO_WEEK)
    if weeks.any():
        stripped[weeks] = stripped[weeks].map(_week_monday)
    if stripped.equals(distinct):
        return values
    return values.map(dict(zip(distinct, stripped, strict=True)))


def _wall_time(value):
    """A timestamp, or a column of them, as written: without the time zone the parser kept."""
    if isinstance(value, pd.Series):
        return value.dt.tz_localize(None) if isinstance(value.dtype, pd.DatetimeTZDtype) else value
    return value.tz_localize(None) if value is not pd.NaT and value.tzinfo is not None else value


def _parse_free_form(values: pd.Series) -> pd.Series:
    try:
        return _wall_time(pd.to_datetime(values, errors="coerce", format="mixed"))
    except ValueError:
        # Different time zones in a form the rule above does not know, such as 20240105T100000+0100: pandas cannot
        # hold them in one column, so each distinct value is read by itself.
        lookup = {value: _wall_time(pd.to_datetime(value, errors="coerce")) for value in values.unique()}
        return pd.to_datetime(values.map(lookup))


def parse_dates(series: pd.Series) -> tuple[pd.Series, str | None]:
    """Parse a text column to timestamps, choosing the best matching format."""
    values = _date_part(series.astype(str).str.strip())
    non_empty = values[values != ""]
    if non_empty.empty:
        return pd.Series(pd.NaT, index=series.index), None
    sample = non_empty.drop_duplicates().head(500)
    best_fmt, best_rate = None, 0.0
    for fmt in DATE_FORMATS:
        rate = pd.to_datetime(sample, format=fmt, errors="coerce").notna().mean()
        if rate > best_rate + 1e-9:
            best_fmt, best_rate = fmt, rate
        if rate == 1.0:
            break
    if best_fmt is not None and best_rate >= 0.8:
        best_fmt = _settle_day_order(sample, best_fmt)
        parsed = pd.to_datetime(values, format=best_fmt, errors="coerce")
        return parsed, best_fmt
    return _parse_free_form(values), "mixed"


ISOLATION_GAP_MONTHS = 12  # a year or more without sales separates a stray row from the history
ISOLATED_MAX_MONTHS = 3
ISOLATED_MAX_SHARE = 0.1


def far_from_the_rest(dates: pd.Series) -> pd.Series:
    """Mark rows dated apart from the file's history, such as 1924 typed for 2024.

    The dates are split into blocks wherever a year or more passes without a sale. The block with the most rows is
    the history. Another block is set aside when it covers at most three months and has at most a tenth of the
    history's rows, so a real history with a gap keeps both sides, while a stray row cannot stretch the series by
    decades of zero sales.
    """
    months = dates.dt.year * 12 + dates.dt.month
    distinct = np.sort(months.unique())
    blocks = pd.Series(np.concatenate([[0], np.cumsum(np.diff(distinct) > ISOLATION_GAP_MONTHS)]), index=distinct)
    block = months.map(blocks)
    rows = block.value_counts()
    main = rows.idxmax()
    span = blocks.value_counts()
    isolated = [
        b
        for b in rows.index
        if b != main and span[b] <= ISOLATED_MAX_MONTHS and rows[b] <= ISOLATED_MAX_SHARE * rows[main]
    ]
    return block.isin(isolated)


def _first_of(month: int) -> pd.Timestamp:
    """The first day of a month counted as year * 12 + month - 1."""
    return pd.Timestamp(year=month // 12, month=month % 12 + 1, day=1)


def _month_numbers(dates: pd.Series) -> pd.Series:
    """Each date's month, counted as year * 12 + month - 1."""
    return dates.dt.year * 12 + dates.dt.month - 1


def months_without_rows(
    dates: pd.Series, besides: frozenset[int] = frozenset()
) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    """The months between the first and the last date that no row is dated in, as runs of (first month, last month).

    Months in *besides*, counted as ``_month_numbers`` counts them, are left out.
    """
    months = set(np.unique(_month_numbers(dates).to_numpy()).tolist())
    runs: list[list[int]] = []
    for month in range(min(months), max(months) + 1):
        if month in months or month in besides:
            continue
        if runs and runs[-1][1] == month - 1:
            runs[-1][1] = month
        else:
            runs.append([month, month])
    return [(_first_of(first), _first_of(last)) for first, last in runs]


def unread_months(kept: pd.Series, unread: pd.Series) -> pd.Series:
    """The rows of *unread* whose month lies between the first and the last *kept* date and has no kept row, by month.

    *unread* holds the dates of rows skipped because their units could not be read. Such a month still counts as a
    month with no sales, but its rows are in the file, so it is not missing from it.
    """
    months = _month_numbers(kept).unique()
    numbers = _month_numbers(unread)
    return numbers[numbers.between(months.min(), months.max()) & ~numbers.isin(months)]


def _and_list(names: list[str], shown: int = 5) -> str:
    if len(names) > shown:
        names = [*names[:shown], f"{len(names) - shown} more"]
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def unread_months_warning(months: pd.Series, lines: list[int], place: str = "line") -> str:
    """Say which months count as months with no sales only because none of their units could be read.

    *months* is ``unread_months``' result, and *lines* the line (or workbook row) of each row of the file.
    """
    named = []
    for month, rows in months.groupby(months, sort=True):
        first = min(lines[i] for i in rows.index)
        more = f" and {len(rows) - 1} more" if len(rows) > 1 else ""
        named.append(f"{_first_of(int(month)):%B %Y} ({place} {first}{more})")
    return (
        f"{len(named)} month(s) have rows, but none whose units could be read, so they count as months with no sales: "
        f"{_and_list(named)}. Fill in the units and upload the file again."
    )


def _month_span(first: pd.Timestamp, last: pd.Timestamp) -> str:
    if first == last:
        return f"{first:%B %Y}"
    return f"{first:%B} to {last:%B %Y}" if first.year == last.year else f"{first:%B %Y} to {last:%B %Y}"


def empty_months_warning(dates: pd.Series, besides: frozenset[int] = frozenset(), shown: int = 5) -> str | None:
    """Say which months have no rows at all, because they are trained on as months in which nothing was sold.

    Months in *besides* have rows that were skipped, and are named by ``unread_months_warning`` instead.
    """
    runs = months_without_rows(dates, besides)
    if not runs:
        return None
    count = sum((last.year - first.year) * 12 + last.month - first.month + 1 for first, last in runs)
    listed = _and_list([_month_span(first, last) for first, last in runs], shown)
    return (
        f"{count} month(s) between the first and the last date have no rows at all, so they count as months with no "
        f"sales: {listed}. If rows are missing from the file, add them and upload it again; if nothing was sold in "
        f"{'that month' if count == 1 else 'those months'}, this warning can be ignored."
    )


CADENCE_NAMES = {3: "quarterly", 6: "half-yearly", 12: "yearly"}


def months_apart(dates: pd.Series) -> int | None:
    """The cadence of a file whose rows fall only every few months: 3 for one row per quarter, 12 for one per year.

    It is the number of months that divides every distance between two months with rows, so a quarterly file with a
    quarter missing is still quarterly, while a missing month or a shop closed for part of the year leaves it at 1 and
    returns ``None``. So does a file with rows in fewer than three months, which is too little to tell a cadence.
    """
    months = np.unique((dates.dt.year * 12 + dates.dt.month).to_numpy())
    if len(months) < 3:
        return None
    step = int(np.gcd.reduce(np.diff(months)))
    return step if step > 1 else None


def cadence_error(dates: pd.Series, step: int) -> str:
    """Refuse a file with rows only every *step* months, whose months in between would be trained on as no sales."""
    name = CADENCE_NAMES.get(step)
    holds = f"{name} sales: its rows fall in" if name else "sales for"
    return (
        f"The file holds {holds} one month out of every {step}, from {dates.min():%B %Y} to {dates.max():%B %Y}. "
        "Forecasts are made month by month, so the months in between would be trained on, and forecast, as months in "
        "which nothing was sold. Upload monthly, weekly or daily sales instead."
    )


def date_parse_rate(series: pd.Series) -> float:
    sample = series.astype(str).str.strip()
    sample = sample[sample != ""].drop_duplicates().head(300)
    if sample.empty:
        return 0.0
    parsed, _ = parse_dates(sample)
    return float(parsed.notna().mean())


def numeric_parse_rate(series: pd.Series) -> float:
    sample = series.astype(str).str.strip()
    sample = sample[sample != ""].head(500)
    if sample.empty:
        return 0.0
    return float(parse_numbers(sample).notna().mean())


# ------------------------------------------------------------------ column mapping


def _header_score(header: str, spec: FieldSpec) -> float:
    norm = _header_text(header)
    if not norm:
        return 0.0
    synonyms = [normalize_text(s) for s in spec.synonyms]
    if norm in synonyms or norm in spec.translations:
        return 1.0
    tokens = set(norm.split())
    best = 0.0
    for syn in synonyms:
        best = max(best, difflib.SequenceMatcher(None, norm, syn).ratio())
    for syn in (*synonyms, *spec.translations):
        syn_tokens = set(syn.split())
        if syn_tokens and syn_tokens <= tokens:
            best = max(best, 0.86 if len(syn_tokens) > 1 else 0.82)
    return best


def _content_ok(frame: pd.DataFrame, column: str, spec: FieldSpec) -> bool:
    if spec.kind == "date":
        return date_parse_rate(frame[column]) >= 0.8
    if spec.kind == "number":
        return numeric_parse_rate(frame[column]) >= 0.8
    return True


def detect_column_mapping(
    frame: pd.DataFrame,
    preprocessor: LlmPreprocessor | None = None,
    overrides: dict[str, str] | None = None,
) -> tuple[dict[str, str], dict[str, str]]:
    """Map canonical field names to CSV columns.

    Returns ``(mapping, methods)`` where *methods* records how every field was
    resolved (``override``, ``synonym``, ``fuzzy``, ``content`` or the name of the
    preprocessing engine that matched it, such as ``gpt2``).
    """
    columns = list(frame.columns)
    mapping: dict[str, str] = {}
    methods: dict[str, str] = {}
    used: set[str] = set()

    for fld, column in (overrides or {}).items():
        if fld not in FIELD_SPECS:
            raise CsvValidationError(f"Unknown field '{fld}' in column mapping override.")
        if column not in columns:
            raise CsvValidationError(f"Column '{column}' (mapped to '{fld}') does not exist in the file.")
        mapping[fld], methods[fld] = column, "override"
        used.add(column)

    order = ["date", "units", "revenue", "category", "product", "notes"]
    # Pass 1: dictionary synonyms / fuzzy match, verified by content
    for fld in order:
        if fld in mapping:
            continue
        spec = FIELD_SPECS[fld]
        scored = sorted(
            ((col, _header_score(col, spec)) for col in columns if col not in used and _may_be(fld, col)),
            key=lambda item: -item[1],
        )
        for col, score in scored:
            if score < 0.8:
                break
            if _content_ok(frame, col, spec):
                mapping[fld] = col
                methods[fld] = "synonym" if score >= 1.0 else "fuzzy"
                used.add(col)
                break

    # Ambiguous "sales" header -> units when no explicit units column
    if "units" not in mapping:
        for col in columns:
            if (
                col not in used
                and _header_text(col) in AMBIGUOUS_UNITS_HEADERS
                and numeric_parse_rate(frame[col]) >= 0.8
            ):
                mapping["units"], methods["units"] = col, "synonym"
                used.add(col)
                if mapping.get("revenue") == col:  # pragma: no cover - defensive
                    mapping.pop("revenue")
                break

    # A column named for the units whose values start with a number but cannot be read, such as "3 pcs", is the units
    # column with text added: no other number column, such as a price, may be taken for the units in its place.
    spoilt_units = "units" not in mapping and _starts_with_numbers(frame, _named_column(frame, "units", used))

    fallback = _ContentFallback(frame)

    # Pass 2: the language model's semantic match for still-unmapped fields
    if preprocessor is not None:
        remaining = [c for c in columns if c not in used and not _names_elsewhere(c)]
        for fld in order:
            if fld in mapping or not remaining or (fld == "units" and spoilt_units):
                continue
            spec = FIELD_SPECS[fld]
            kept = fallback.kept_for_required(used, mapping, spoilt_units) if spec.kind == "text" else set()
            candidates = {c: c for c in remaining if c not in kept and _may_be(fld, c) and _content_ok(frame, c, spec)}
            if not candidates:
                continue
            best_col, best_sim = None, -1.0
            for col in candidates:
                key, sim = preprocessor.best_match(col, {f: FIELD_SPECS[f].description for f in order})
                if key == fld and sim > best_sim:
                    best_col, best_sim = col, sim
            if best_col is not None:
                mapping[fld], methods[fld] = best_col, preprocessor.engine_name
                used.add(best_col)
                remaining.remove(best_col)

    # Pass 3: content-based fallback for required fields
    if "date" not in mapping:
        date_cols = fallback.dates(used)
        if date_cols:
            mapping["date"], methods["date"] = date_cols[0], "content"
            used.add(date_cols[0])
    if "units" not in mapping and not spoilt_units:
        numeric_cols = fallback.units(used)
        if len(numeric_cols) == 1:
            mapping["units"], methods["units"] = numeric_cols[0], "content"
            used.add(numeric_cols[0])

    missing = [f for f, spec in FIELD_SPECS.items() if spec.required and f not in mapping]
    if missing:
        raise CsvValidationError(_missing_columns_message(frame, missing, mapping, methods))
    return mapping, methods


class _ContentFallback:
    """The columns the content fallback may read as the date or the units, worked out once for a file."""

    def __init__(self, frame: pd.DataFrame) -> None:
        self._frame = frame

    @cached_property
    def _date_like(self) -> list[str]:
        frame = self._frame
        return [c for c in frame.columns if date_parse_rate(frame[c]) >= 0.9 and numeric_parse_rate(frame[c]) < 0.5]

    @cached_property
    def _units_like(self) -> list[str]:
        frame = self._frame
        return [c for c in frame.columns if _may_be("units", c) and numeric_parse_rate(frame[c]) >= 0.9]

    def dates(self, taken: set[str]) -> list[str]:
        """The columns not in *taken* that hold dates, not numbers."""
        return [c for c in self._date_like if c not in taken]

    def units(self, taken: set[str]) -> list[str]:
        """The columns not in *taken* that hold numbers and whose name does not say they are something else."""
        return [c for c in self._units_like if c not in taken]

    def kept_for_required(self, used: set[str], mapping: dict[str, str], spoilt_units: bool) -> set[str]:
        """The columns a text field may not take from the language-model pass while the date or units is still missing.

        The language model matches a header by its meaning, whatever the column holds, so "Quarter", "When" or
        "Shipped" can be taken for the category. When such a column is the only one left that the content fallback
        could read as the date, or as the units, it is kept for them: otherwise the file is refused for a missing date
        or units column that it has.
        """
        kept: set[str] = set()
        if "date" not in mapping and len(dates := self.dates(used)) == 1:
            kept.update(dates)
        if "units" not in mapping and not spoilt_units and len(units := self.units(used)) == 1:
            kept.update(units)
        return kept


def _name_words(column: str) -> list[str]:
    """The words of a column's name, with "UnitPrice" read as "Unit Price"."""
    return _header_text(re.sub(r"(?<=[a-z])(?=[A-Z])", " ", str(column))).split()


def _may_be(fld: str, column: str) -> bool:
    """False for a column whose name says it is not *fld*, such as "Unit Price", "Store" or "Week" for the units.

    Such a column holds numbers, so it would otherwise be taken for the units by its contents, or by the "unit" in its
    name, and a model would be trained on prices, store numbers or week numbers. A column named for the sales, such
    as "Ventas", is not the category, the product or the notes.
    """
    if FIELD_SPECS[fld].kind == "text":
        # A column named for the sales holds numbers, even when its name looks like "events", as "Ventas" does.
        return _header_text(column) not in AMBIGUOUS_UNITS_HEADERS
    if fld != "units":
        return True
    names = _name_words(column)
    words = set(names)
    quantity = bool(words & _QUANTITY_WORDS) or names[-1:] == ["sales"]
    money = words & _MONEY_WORDS or any(word.endswith(_MONEY_ENDINGS) for word in words)
    return not (money or (words & _NOT_UNITS_WORDS and not quantity))


def _names_elsewhere(column: str) -> bool:
    """True for a column named only for the store, period or trading partner, such as "Store", "StoreID" or "Week No".

    The language-model pass leaves such a column out. A name that also says what it holds, such as "Store Category" or
    "Week Qty", is not one, and the dictionary match before that pass is not affected.
    """
    words = set(_name_words(column))
    return bool(words & _ELSEWHERE_WORDS) and words <= _ELSEWHERE_WORDS | _LABEL_WORDS


def _named_column(frame: pd.DataFrame, fld: str, taken: set[str]) -> str | None:
    """The column whose name best matches *fld*, whatever it holds, among those not in *taken*."""
    spec = FIELD_SPECS[fld]
    best, best_score = None, 0.8
    for column in frame.columns:
        if column in taken or not _may_be(fld, column):
            continue
        score = _header_score(column, spec)
        if fld == "units" and normalize_text(column) in AMBIGUOUS_UNITS_HEADERS:
            score = max(score, 0.8)
        if score >= best_score and (best is None or score > best_score):
            best, best_score = column, score
    return best


_STARTS_WITH_NUMBER = re.compile(r"[(+\-]?[$€£¥₹₽]?\s*\d")


def _starts_with_numbers(frame: pd.DataFrame, column: str | None) -> bool:
    """True when most of a column's values start with a number, as "3 pcs" does and a unit code such as "CS12" not."""
    if column is None:
        return False
    sample = frame[column].astype(str).str.strip()
    sample = sample[sample != ""].head(500)
    return not sample.empty and bool(sample.str.match(_STARTS_WITH_NUMBER).mean() >= 0.8)


def _unreadable_values(series: pd.Series, kind: str, shown: int = 3) -> list[str]:
    """The first few different values of a date or number column that cannot be read as one."""
    readable = _is_date if kind == "date" else lambda value: not np.isnan(_parse_number(value))
    values = series.astype(str).str.strip()
    found = []
    for value in values[values != ""].drop_duplicates().head(500):
        if not readable(value):
            found.append(value)
            if len(found) == shown:
                break
    return found


def _looks_like_excel_dates(values: list[str]) -> bool:
    """True for whole numbers such as 45296, which is how Excel stores 5 January 2024 in a cell not shown as a date."""
    return bool(values) and all(value.isdigit() and 20_000 <= int(value) <= 80_000 for value in values)


def _unreadable_column_message(frame: pd.DataFrame, fld: str, column: str) -> str:
    kind = FIELD_SPECS[fld].kind
    values = _unreadable_values(frame[column], kind)
    examples = [f"'{value}'" for value in values]
    such_as = ""
    if examples:
        listed = examples[0] if len(examples) == 1 else f"{', '.join(examples[:-1])} and {examples[-1]}"
        such_as = f", such as {listed}"
    found = f"The '{column}' column was found, but too many of its values are not {kind}s{such_as}."
    if kind == "number":
        return (
            f"{found} Keep only the number of units in each cell, for example 12 rather than 12 pcs, and upload the "
            "file again."
        )
    if _looks_like_excel_dates(values):
        return (
            f"{found} Numbers like these are dates as Excel stores them: format the column as dates in Excel, save the "
            "file and upload it again."
        )
    return (
        f"{found} Write the dates in a format such as 2024-03-31, 03/31/2024 or 31.03.2024 and upload the file again."
    )


def _missing_columns_message(
    frame: pd.DataFrame, missing: list[str], mapping: dict[str, str], methods: dict[str, str]
) -> str:
    """Explain why the date or units column was not found.

    A column that has the field's name but values that cannot be read is named, with a few of those values, instead of
    asking for a column that is already there to be renamed. A column taken for another field only by its contents
    may still be named: a date column written as numbers is otherwise taken for the units.
    """
    taken = {column for fld, column in mapping.items() if methods.get(fld) != "content"}
    parts, not_found, named = [], [], set()
    for fld in missing:
        column = _named_column(frame, fld, taken)
        if column is None:
            not_found.append(fld)
        else:
            parts.append(_unreadable_column_message(frame, fld, column))
            taken.add(column)
            named.add(column)
    if not_found:
        readable = {"date": "a date column", "units": "a units sold / quantity column"}
        names = {"date": "'Date'", "units": "'Units Sold'"}
        passed_over = ""
        # The date, the revenue and a column named above are accounted for; a column given to a text field is not.
        explained = {column for fld, column in mapping.items() if FIELD_SPECS[fld].kind != "text"} | named
        if "units" in not_found:
            others = [
                f"'{c}'"
                for c in frame.columns
                if c not in explained and not _may_be("units", c) and numeric_parse_rate(frame[c]) >= 0.8
            ]
            if others:
                listed = others[0] if len(others) == 1 else f"{', '.join(others[:-1])} and {others[-1]}"
                one = len(others) == 1
                passed_over = (
                    f" {listed} {'was' if one else 'were'} not taken for the units sold, because "
                    f"{'its name says it holds' if one else 'their names say they hold'} something else."
                )
        parts.append(
            "Could not find "
            + " and ".join(readable[m] for m in not_found)
            + f". Columns found: {', '.join(frame.columns)}.{passed_over} Rename the columns (e.g. "
            + ", ".join(names[m] for m in not_found)
            + ") or provide an explicit column mapping."
        )
    return " ".join(parts)


# ---------------------------------------------------------------------- main entry


def _where(table: CsvTable, written: pd.Series, rows: pd.Index, shown: int = 5) -> str:
    """The dates of *rows* as the file writes them, with their lines (rows, in a workbook): the first few, then a count."""
    place = "row" if table.sheet else "line"
    named = [f"{str(written[i]).strip()} ({place} {table.lines[i]})" for i in rows[:shown]]
    more = f" and {len(rows) - len(named)} more" if len(rows) > len(named) else ""
    return f"{', '.join(named)}{more}"


FORMULA_ADVICE = (
    "Open the workbook in Excel and save it, so that Excel stores the values of its formulas, then upload it again."
)
# How many rows of a workbook are searched for formulas without a saved value when it cannot be read at all.
FORMULA_SEARCH_ROWS = 200


def _formula_note(data: bytes, table: CsvTable, column: str, rows: pd.Index) -> str:
    """A sentence saying how many of *rows* have a formula with no saved value in *column*, or "" if none has.

    Only for a workbook, and only its empty cells are looked up, so a workbook saved by Excel is read once.
    """
    if not table.sheet or not len(rows):
        return ""
    index = table.frame.columns.get_loc(column)
    cells = table.frame[column]
    empty = [i for i in rows if not str(cells.iloc[i]).strip()]
    found = workbook.formulas_without_values(data, [(table.lines[i], index) for i in empty])
    if not found:
        return ""
    (row, col), formula = min(found.items())
    verb = "is a formula" if len(found) == 1 else "are formulas"
    return (
        f" {len(found)} of them {verb} without a saved value (first one: cell {workbook.cell_name(row, col)}, "
        f"{formula}), as workbooks written by scripts and some exports hold them. {FORMULA_ADVICE}"
    )


def _formulas_in_sheet(data: bytes, table: CsvTable) -> str:
    """A sentence for a workbook whose first rows hold formulas with no saved value, or ""."""
    if not table.sheet:
        return ""
    head = table.frame.head(FORMULA_SEARCH_ROWS)
    cells = [
        (table.lines[i], j) for j in range(head.shape[1]) for i in range(len(head)) if not str(head.iat[i, j]).strip()
    ]
    found = workbook.formulas_without_values(data, cells)
    if not found:
        return ""
    (row, col), formula = min(found.items())
    return (
        f"The workbook holds formulas without a saved value, which read as empty cells (first one: cell "
        f"{workbook.cell_name(row, col)}, {formula}), as workbooks written by scripts and some exports do. "
        f"{FORMULA_ADVICE}"
    )


def parse_sales_csv(
    data: bytes,
    preprocessor: LlmPreprocessor | None = None,
    overrides: dict[str, str] | None = None,
) -> ParsedSales:
    table = read_table(data)
    try:
        return _parse_table(data, table, preprocessor, overrides)
    except CsvValidationError as exc:
        # The cells a workbook's formulas left empty may be why nothing could be read.
        if note := _formulas_in_sheet(data, table):
            raise CsvValidationError(f"{exc} {note}") from exc
        raise


def _parse_table(
    data: bytes,
    table: CsvTable,
    preprocessor: LlmPreprocessor | None,
    overrides: dict[str, str] | None,
) -> ParsedSales:
    raw = table.frame
    mapping, methods = detect_column_mapping(raw, preprocessor, overrides)
    warnings: list[str] = []
    if table.other_sheets:
        others = [f"'{name}'" for name in table.other_sheets]
        listed = others[0] if len(others) == 1 else f"{', '.join(others[:-1])} and {others[-1]}"
        warnings.append(
            f"Only the first sheet of the workbook, '{table.sheet}', was read; {listed} "
            f"{'was' if len(others) == 1 else 'were'} not. To upload another sheet, move it to the front in Excel and "
            "upload the workbook again."
        )
    total = len(raw) + len(table.dropped_lines)
    if table.dropped_lines:
        warnings.append(
            f"{len(table.dropped_lines)} row(s) skipped because they have more values than the header has columns, "
            f"usually from '{table.delimiter}' inside text without quotes (first one: line {table.dropped_lines[0]})."
        )

    dates, date_format = parse_dates(raw[mapping["date"]])
    if day_order := day_order_warning(raw[mapping["date"]], date_format):
        warnings.append(day_order)
    number_columns = {fld: raw[mapping[fld]] for fld in ("units", "revenue") if fld in mapping}
    marks, number_warnings = decimal_marks(number_columns, table.delimiter, date_format)
    warnings.extend(number_warnings)
    units = parse_numbers(raw[mapping["units"]], marks["units"])
    clean = pd.DataFrame({"date": dates.dt.normalize(), "units": units})
    clean["revenue"] = parse_numbers(raw[mapping["revenue"]], marks["revenue"]) if "revenue" in mapping else np.nan
    for fld, target in (("product", "product"), ("category", "category"), ("notes", "note")):
        if fld in mapping:
            values = raw[mapping[fld]].astype(str).str.strip().str.slice(0, 500 if fld == "notes" else 255)
            clean[target] = values.where(values != "", None)
        else:
            clean[target] = None

    bad_date = clean["date"].isna()
    bad_units = clean["units"].isna()
    if bad_date.any():
        note = _formula_note(data, table, mapping["date"], clean.index[bad_date])
        warnings.append(f"{int(bad_date.sum())} row(s) skipped because the date could not be parsed.{note}")
    unreadable = bad_units & ~bad_date
    if unreadable.any():
        written_units = raw[mapping["units"]][unreadable].astype(str).str.strip()
        shown = written_units.map(lambda value: f"'{value}'" if value else "an empty cell")
        note = _formula_note(data, table, mapping["units"], clean.index[unreadable])
        warnings.append(
            f"{int(unreadable.sum())} row(s) skipped because units were missing, not numeric or impossibly large: "
            f"{_where(table, shown, clean.index[unreadable])}.{note}"
        )
    unread = clean.loc[unreadable, "date"]
    clean = clean.loc[~(bad_date | bad_units)].copy()
    negative = int((clean["units"] < 0).sum())
    if negative:
        warnings.append(f"{negative} row(s) have negative units (returns); they are netted against sales.")
    if clean.empty:
        raise CsvValidationError("No valid rows found: every row is missing a valid date or units value.")

    written = raw[mapping["date"]]
    today = pd.Timestamp.today().normalize()
    future = clean["date"] > today
    if future.any():
        warnings.append(
            f"{int(future.sum())} row(s) skipped because they are dated in the future, after today "
            f"({today.day} {today:%B %Y}): {_where(table, written, clean.index[future])}. Sales cannot have happened "
            "yet; if a year was mistyped, correct it and upload the file again."
        )
        clean = clean.loc[~future]
    if clean.empty:
        raise CsvValidationError(
            f"No valid rows found: every row is dated in the future, after today ({today.day} {today:%B %Y})."
        )

    stray = far_from_the_rest(clean["date"])
    if stray.any():
        kept = clean.loc[~stray, "date"]
        warnings.append(
            f"{int(stray.sum())} row(s) skipped because their dates are far from the rest of the file, which runs from "
            f"{kept.min():%B %Y} to {kept.max():%B %Y}: {_where(table, written, clean.index[stray])}. If a year was "
            "mistyped, correct it and upload the file again."
        )
        clean = clean.loc[~stray]
    if step := months_apart(clean["date"]):
        raise CsvValidationError(cadence_error(clean["date"], step))
    lost = unread_months(clean["date"], unread)
    if len(lost):
        warnings.append(unread_months_warning(lost, table.lines, "row" if table.sheet else "line"))
    if empty := empty_months_warning(clean["date"], frozenset(lost.tolist())):
        warnings.append(empty)

    clean = clean.sort_values("date", kind="stable").reset_index(drop=True)
    return ParsedSales(
        frame=clean,
        column_mapping=mapping,
        mapping_methods=methods,
        total_rows=total,
        rejected_rows=total - len(clean),
        warnings=warnings,
        date_format=date_format,
        delimiter=table.delimiter,
        encoding=table.encoding,
        sheet=table.sheet,
    )
