"""Generate a realistic (and deliberately messy) retail sales CSV for demos and tests.

The file mimics a point-of-sale export:

* daily sales per product for several years (``MM/DD/YYYY`` dates)
* inconsistent category spellings ("Electronics", "ELEC.", "electronic", ...)
* free-text store notes describing promotions, stock-outs, closures and holidays
* revenue formatted as text with currency symbols and thousands separators
* a handful of invalid rows that the importer must reject

Usage::

    python scripts/generate_sample_data.py --out ../sample-data/historical_sales_data.csv
"""

from __future__ import annotations

import argparse
import csv
from datetime import date, timedelta
from pathlib import Path

import numpy as np

CATEGORIES = {
    "Electronics": {
        "variants": ["electronics", "ELEC.", "Electronic"],
        "products": [
            ("Wireless Earbuds", 59.0),
            ("USB-C Charger", 19.0),
            ("Bluetooth Speaker", 45.0),
            ("Smart Watch", 149.0),
            ("HDMI Cable", 9.5),
        ],
        "season": {11: 1.15, 12: 1.35, 8: 1.12},
    },
    "Home & Garden": {
        "variants": ["Home and Garden", "home & garden", "HOME & GARDEN"],
        "products": [
            ("Ceramic Planter", 24.0),
            ("LED Desk Lamp", 32.0),
            ("Garden Hose", 29.0),
            ("Throw Pillow", 18.0),
            ("Storage Basket", 15.0),
        ],
        "season": {4: 1.25, 5: 1.35, 6: 1.25, 12: 1.05},
    },
    "Grocery": {
        "variants": ["Groceries", "GROCERY", "grocery"],
        "products": [
            ("Organic Coffee Beans", 12.0),
            ("Sparkling Water 12pk", 6.5),
            ("Granola Bars", 4.5),
            ("Olive Oil", 9.0),
            ("Pasta Sauce", 3.5),
        ],
        "season": {11: 1.15, 12: 1.2},
    },
    "Toys & Games": {
        "variants": ["Toys and Games", "toys & games", "Toys"],
        "products": [
            ("Building Blocks Set", 39.0),
            ("Board Game Classic", 25.0),
            ("Plush Bear", 14.0),
            ("Puzzle 1000pc", 17.0),
        ],
        "season": {11: 1.4, 12: 1.9},
    },
    "Apparel": {
        "variants": ["apparel", "APPAREL", "Apparel "],
        "products": [
            ("Cotton T-Shirt", 15.0),
            ("Denim Jeans", 49.0),
            ("Running Socks 3pk", 11.0),
            ("Rain Jacket", 79.0),
            ("Baseball Cap", 19.0),
        ],
        "season": {3: 1.1, 8: 1.2, 9: 1.1, 12: 1.15},
    },
    "Health & Beauty": {
        "variants": ["Health and Beauty", "health & beauty", "Beauty"],
        "products": [
            ("Moisturizing Cream", 16.0),
            ("Vitamin C Tablets", 11.0),
            ("Shampoo", 8.0),
            ("Sunscreen SPF50", 13.0),
        ],
        "season": {6: 1.2, 7: 1.25, 12: 1.1},
    },
}

BASE_SEASON = {
    1: 0.82,
    2: 0.84,
    3: 0.92,
    4: 0.96,
    5: 1.0,
    6: 1.02,
    7: 1.04,
    8: 1.06,
    9: 0.96,
    10: 1.0,
    11: 1.18,
    12: 1.32,
}

RECURRING_PROMOS = [
    # (month, start_day, end_day, categories or None for all, note, uplift)
    (3, 18, 31, ["Home & Garden"], "Spring clearance event", 1.45),
    (7, 8, 21, ["Apparel", "Home & Garden"], "Summer sale - 20% off", 1.6),
    (8, 12, 31, ["Electronics", "Apparel"], "Back to school deals", 1.5),
    (11, 22, 30, None, "Black Friday doorbusters", 1.9),
]
RANDOM_PROMO_NOTES = [
    "BOGO weekend",
    "Weekly flyer special",
    "Loyalty members double points",
    "Flash sale 25% off",
    "Coupon event in store",
    "Bundle deal: buy 2 save 15%",
]
DISRUPTION_NOTES = [
    ("Supplier delay, shelves empty", 0.25, (6, 12), "category"),
    ("Out of stock - distribution center issue", 0.2, (5, 10), "category"),
    ("Truck did not arrive", 0.5, (2, 3), "category"),
    ("POS system down most of day", 0.45, (1, 1), "store"),
    ("Store closed due to snowstorm", 0.0, (1, 2), "store"),
]
HOLIDAY_NOTES = [
    ((12, 15), (12, 24), "Christmas rush"),
    ((2, 10), (2, 14), "Valentine's Day gifts"),
    ((10, 25), (10, 31), "Halloween week"),
    ((5, 8), (5, 12), "Mother's Day weekend"),
]
OTHER_NOTES = ["New display installed", "Price check completed", "Normal day", "Shelf reorganised", "Staff training"]


def generate(start: date, end: date, seed: int = 42, invalid_rows: int = 6) -> list[list[str]]:
    rng = np.random.default_rng(seed)
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    n_days = len(days)
    day_index = {d: i for i, d in enumerate(days)}
    products = [(cat, name, price) for cat, spec in CATEGORIES.items() for name, price in spec["products"]]
    cat_names = list(CATEGORIES)

    # per (day, category) multipliers and notes
    factor = {c: np.ones(n_days) for c in cat_names}
    notes: dict[tuple[int, str], str] = {}

    def apply(day_from: date, day_to: date, cats, note: str, mult: float, override: bool = True) -> None:
        d = day_from
        while d <= day_to:
            if d in day_index:
                i = day_index[d]
                for c in cats or cat_names:
                    factor[c][i] *= mult
                    if override or (i, c) not in notes:
                        notes[(i, c)] = note
            d += timedelta(days=1)

    years = range(start.year, end.year + 1)
    for year in years:
        for month, d0, d1, cats, note, uplift in RECURRING_PROMOS:
            apply(date(year, month, d0), date(year, month, d1), cats, note, uplift)
        for (m0, d0), (m1, d1), note in HOLIDAY_NOTES:
            apply(date(year, m0, d0), date(year, m1, d1), None, note, 1.0, override=False)
        # random promotions
        for _ in range(5):
            month = int(rng.integers(1, 13))
            s = date(year, month, int(rng.integers(1, 22)))
            cats = list(rng.choice(cat_names, size=int(rng.integers(1, 3)), replace=False))
            apply(
                s,
                s + timedelta(days=int(rng.integers(3, 8))),
                cats,
                str(rng.choice(RANDOM_PROMO_NOTES)),
                float(rng.uniform(1.35, 1.7)),
            )
        # random disruptions
        for _ in range(4):
            note, mult, (lo, hi), kind = DISRUPTION_NOTES[int(rng.integers(0, len(DISRUPTION_NOTES)))]
            month = int(rng.integers(1, 3)) if "snow" in note else int(rng.integers(1, 13))
            s = date(year, month, int(rng.integers(1, 20)))
            cats = None if kind == "store" else [str(rng.choice(cat_names))]
            apply(s, s + timedelta(days=int(rng.integers(lo, hi + 1)) - 1), cats, note, mult)

    rows: list[list[str]] = []
    total_days = (end - start).days or 1
    for i, d in enumerate(days):
        t = (d - start).days / total_days
        trend = 1.0 + 0.55 * t + 0.1 * t * t
        weekday = 1.3 if d.weekday() >= 5 else 1.0
        for cat, name, price in products:
            spec = CATEGORIES[cat]
            season = BASE_SEASON[d.month] * spec["season"].get(d.month, 1.0)
            base = 11.0 * (40.0 / price) ** 0.35
            lam = max(0.05, base * trend * season * weekday * factor[cat][i])
            units = int(rng.poisson(lam))
            if units == 0 and rng.random() < 0.6:
                continue  # many POS exports omit zero-sale rows
            label = cat
            if rng.random() < 0.18:
                label = str(rng.choice(spec["variants"]))
            note = notes.get((i, cat), "")
            if not note and rng.random() < 0.004:
                note = str(rng.choice(OTHER_NOTES))
            revenue = units * price * float(rng.uniform(0.97, 1.0))
            rev_text = f"${revenue:,.2f}" if rng.random() < 0.3 else f"{revenue:.2f}"
            rows.append([d.strftime("%m/%d/%Y"), name, label, str(units), rev_text, note])

    for k in range(invalid_rows):
        idx = int(rng.integers(0, len(rows)))
        bad = list(rows[idx])
        if k % 2 == 0:
            bad[0] = "N/A"
        else:
            bad[3] = ""
        rows.insert(idx, bad)
    return rows


def write_csv(path: Path, rows: list[list[str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["Order Date", "Product Name", "Product Category", "Units Sold", "Revenue ($)", "Store Notes"])
        writer.writerows(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=Path("sample-data/historical_sales_data.csv"))
    parser.add_argument("--start", default="2021-01-01")
    parser.add_argument("--end", default="2024-12-31")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    rows = generate(date.fromisoformat(args.start), date.fromisoformat(args.end), args.seed)
    write_csv(args.out, rows)
    print(f"Wrote {len(rows):,} rows to {args.out} ({args.out.stat().st_size / 1e6:.2f} MB)")


if __name__ == "__main__":
    main()
