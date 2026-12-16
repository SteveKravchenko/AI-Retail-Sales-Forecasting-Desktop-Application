"""CSV parsing, schema detection and validation for uploaded sales files.

The ingest pipeline is deliberately tolerant of the messy exports retailers
produce (point-of-sale systems, ERPs, spreadsheets):

* encoding detection (UTF-8 with/without BOM, Windows-1252, Latin-1)
* delimiter sniffing (``,`` ``;`` tab ``|``)
* header mapping to canonical fields via synonyms, fuzzy matching and GPT-2
  semantic similarity, verified against the column *contents*
* robust date parsing (ISO, US, European, month-only formats)
* robust number parsing (currency symbols, thousands separators, European
  decimals, accounting-style negatives)
"""

from __future__ import annotations

import csv
import difflib
import io
import logging
import re
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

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
    ),
}

# "sales" alone is ambiguous: it is used for units when no explicit units column exists.
AMBIGUOUS_UNITS_HEADERS = ("sales", "total sales", "net sales")

DATE_FORMATS = (
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%m/%d/%Y",
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%m-%d-%Y",
    "%d.%m.%Y",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
    "%m/%d/%Y %H:%M",
    "%d/%m/%Y %H:%M",
    "%m/%d/%y",
    "%d/%m/%y",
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
    delimiter: str = ","
    encoding: str = "utf-8"


# --------------------------------------------------------------------------- reading


def decode_bytes(data: bytes) -> tuple[str, str]:
    for encoding in ENCODINGS:
        try:
            return data.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    raise CsvValidationError("Unable to decode the file. Please save it as UTF-8 CSV.")  # pragma: no cover


def sniff_delimiter(text: str) -> str:
    sample = "\n".join(text.splitlines()[:20])
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        counts = {d: sample.count(d) for d in (",", ";", "\t", "|")}
        best = max(counts, key=counts.get)
        return best if counts[best] else ","


def read_csv_bytes(data: bytes) -> tuple[pd.DataFrame, str, str]:
    if not data or not data.strip():
        raise CsvValidationError("The uploaded file is empty.")
    if b"\x00" in data[:4096]:
        raise CsvValidationError("The uploaded file looks like a binary file, not a CSV text file.")
    text, encoding = decode_bytes(data)
    delimiter = sniff_delimiter(text)
    try:
        frame = pd.read_csv(
            io.StringIO(text),
            sep=delimiter,
            dtype=str,
            keep_default_na=False,
            skipinitialspace=True,
            skip_blank_lines=True,
            on_bad_lines="skip",
            engine="python",
        )
    except (pd.errors.ParserError, pd.errors.EmptyDataError) as exc:
        raise CsvValidationError(f"Could not parse the CSV file: {exc}") from exc
    frame.columns = _dedupe_headers([str(c).strip() for c in frame.columns])
    frame = frame.loc[~(frame.apply(lambda col: col.str.strip()) == "").all(axis=1)].reset_index(drop=True)
    if frame.empty:
        raise CsvValidationError("The CSV file has a header row but no data rows.")
    return frame, delimiter, encoding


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


def _parse_number(raw: str) -> float:
    if raw is None:
        return np.nan
    value = str(raw).strip()
    if not value or value.lower() in {"na", "n/a", "nan", "null", "none", "-", "--"}:
        return np.nan
    negative = value.startswith("(") and value.endswith(")")
    value = value.strip("()")
    value = _CURRENCY_RE.sub("", value)
    if value.endswith("-"):
        negative, value = True, value[:-1]
    if "," in value and "." in value:
        if value.rfind(",") > value.rfind("."):  # European 1.234,56
            value = value.replace(".", "").replace(",", ".")
        else:  # 1,234.56
            value = value.replace(",", "")
    elif "," in value:
        parts = value.split(",")
        # 1,234 / 12,345,678 are thousands separators; 12,5 is a decimal comma
        if len(parts) > 2 or (len(parts) == 2 and len(parts[1]) == 3 and parts[0].lstrip("-").isdigit()):
            value = value.replace(",", "")
        else:
            value = value.replace(",", ".")
    try:
        number = float(value)
    except ValueError:
        return np.nan
    return -abs(number) if negative else number


def parse_numbers(series: pd.Series) -> pd.Series:
    uniques = series.dropna().unique()
    lookup = {u: _parse_number(u) for u in uniques}
    return series.map(lookup).astype(float)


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
    values = series.astype(str).str.strip()
    sample = values[values != ""].drop_duplicates()
    readings = _readings(sample, fmt)
    if readings is None:
        return None
    chosen, other = readings
    position = int((chosen.notna() & other.notna() & (chosen != other)).to_numpy().argmax())
    example = chosen.iloc[position]
    order = "day/month/year" if fmt.index("%d") < fmt.index("%m") else "month/day/year"
    return (
        f"The dates fit both day/month/year and month/day/year. They were read as {order}, so "
        f"{sample.iloc[position]} is {example.day} {example:%B %Y}. If that is wrong, save the dates as "
        "YYYY-MM-DD and upload the file again."
    )


def parse_dates(series: pd.Series) -> tuple[pd.Series, str | None]:
    """Parse a text column to timestamps, choosing the best matching format."""
    values = series.astype(str).str.strip()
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
    parsed = pd.to_datetime(values, errors="coerce", format="mixed")
    return parsed, "mixed"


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
    norm = normalize_text(header)
    if not norm:
        return 0.0
    synonyms = [normalize_text(s) for s in spec.synonyms]
    if norm in synonyms:
        return 1.0
    tokens = set(norm.split())
    best = 0.0
    for syn in synonyms:
        best = max(best, difflib.SequenceMatcher(None, norm, syn).ratio())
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
    resolved (``override``, ``synonym``, ``fuzzy``, ``gpt2`` or ``content``).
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
            ((col, _header_score(col, spec)) for col in columns if col not in used),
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
                and normalize_text(col) in AMBIGUOUS_UNITS_HEADERS
                and numeric_parse_rate(frame[col]) >= 0.8
            ):
                mapping["units"], methods["units"] = col, "synonym"
                used.add(col)
                if mapping.get("revenue") == col:  # pragma: no cover - defensive
                    mapping.pop("revenue")
                break

    # Pass 2: GPT-2 semantic similarity for still-unmapped fields
    if preprocessor is not None:
        remaining = [c for c in columns if c not in used]
        for fld in order:
            if fld in mapping or not remaining:
                continue
            spec = FIELD_SPECS[fld]
            candidates = {c: c for c in remaining if _content_ok(frame, c, spec)}
            if not candidates:
                continue
            best_col, best_sim = None, -1.0
            for col in candidates:
                key, sim = preprocessor.best_match(col, {f: FIELD_SPECS[f].description for f in order})
                if key == fld and sim > best_sim:
                    best_col, best_sim = col, sim
            if best_col is not None:
                mapping[fld], methods[fld] = best_col, "gpt2"
                used.add(best_col)
                remaining.remove(best_col)

    # Pass 3: content-based fallback for required fields
    if "date" not in mapping:
        for col in columns:
            if col not in used and date_parse_rate(frame[col]) >= 0.9 and numeric_parse_rate(frame[col]) < 0.5:
                mapping["date"], methods["date"] = col, "content"
                used.add(col)
                break
    if "units" not in mapping:
        numeric_cols = [c for c in columns if c not in used and numeric_parse_rate(frame[c]) >= 0.9]
        if len(numeric_cols) == 1:
            mapping["units"], methods["units"] = numeric_cols[0], "content"
            used.add(numeric_cols[0])

    missing = [f for f, spec in FIELD_SPECS.items() if spec.required and f not in mapping]
    if missing:
        readable = {"date": "a date column", "units": "a units sold / quantity column"}
        raise CsvValidationError(
            "Could not find "
            + " and ".join(readable[m] for m in missing)
            + f". Columns found: {', '.join(columns)}. Rename the columns (e.g. 'Date', 'Units Sold') "
            "or provide an explicit column mapping."
        )
    return mapping, methods


# ---------------------------------------------------------------------- main entry


def parse_sales_csv(
    data: bytes,
    preprocessor: LlmPreprocessor | None = None,
    overrides: dict[str, str] | None = None,
) -> ParsedSales:
    raw, delimiter, encoding = read_csv_bytes(data)
    mapping, methods = detect_column_mapping(raw, preprocessor, overrides)
    warnings: list[str] = []
    total = len(raw)

    dates, date_format = parse_dates(raw[mapping["date"]])
    if day_order := day_order_warning(raw[mapping["date"]], date_format):
        warnings.append(day_order)
    units = parse_numbers(raw[mapping["units"]])
    clean = pd.DataFrame({"date": dates.dt.normalize(), "units": units})
    clean["revenue"] = parse_numbers(raw[mapping["revenue"]]) if "revenue" in mapping else np.nan
    for fld, target in (("product", "product"), ("category", "category"), ("notes", "note")):
        if fld in mapping:
            values = raw[mapping[fld]].astype(str).str.strip().str.slice(0, 500 if fld == "notes" else 255)
            clean[target] = values.where(values != "", None)
        else:
            clean[target] = None

    bad_date = clean["date"].isna()
    bad_units = clean["units"].isna()
    if bad_date.any():
        warnings.append(f"{int(bad_date.sum())} row(s) skipped because the date could not be parsed.")
    if (bad_units & ~bad_date).any():
        warnings.append(
            f"{int((bad_units & ~bad_date).sum())} row(s) skipped because units were missing or not numeric."
        )
    clean = clean.loc[~(bad_date | bad_units)].copy()
    negative = int((clean["units"] < 0).sum())
    if negative:
        warnings.append(f"{negative} row(s) have negative units (returns); they are netted against sales.")
    if clean.empty:
        raise CsvValidationError("No valid rows found: every row is missing a valid date or units value.")

    future_cutoff = pd.Timestamp.today().normalize() + pd.DateOffset(years=1)
    too_far = clean["date"] > future_cutoff
    if too_far.any():
        warnings.append(f"{int(too_far.sum())} row(s) dated more than a year in the future were skipped.")
        clean = clean.loc[~too_far]
    if clean.empty:  # pragma: no cover - defensive
        raise CsvValidationError("No valid rows remain after validation.")

    clean = clean.sort_values("date", kind="stable").reset_index(drop=True)
    return ParsedSales(
        frame=clean,
        column_mapping=mapping,
        mapping_methods=methods,
        total_rows=total,
        rejected_rows=total - len(clean),
        warnings=warnings,
        date_format=date_format,
        delimiter=delimiter,
        encoding=encoding,
    )
