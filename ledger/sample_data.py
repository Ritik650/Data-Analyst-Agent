"""Write a seeded, synthetic expense ledger for a small design studio (Jan-Jun 2026).

All vendors are fictional. The data has a story for the report to find: a marketing
campaign and a laptop purchase in June, and less travel than in May.

Run:  python -m ledger.sample_data            # writes examples/sample_ledger.csv
"""
from __future__ import annotations

import csv
from datetime import date
from pathlib import Path

import numpy as np

OUT = Path(__file__).parent.parent / "examples" / "sample_ledger.csv"
rng = np.random.default_rng(7)
MONTHS = [(2026, m) for m in range(1, 7)]


def _day(year: int, month: int, low: int = 1, high: int = 28) -> date:
    return date(year, month, int(rng.integers(low, high + 1)))


def _amt(mean: float, spread: float) -> float:
    return round(max(mean + rng.normal(0, spread), mean * 0.3), 2)


def generate() -> list[dict]:
    rows = []

    def add(d: date, vendor: str, category: str, amount: float) -> None:
        rows.append({"date": d.isoformat(), "vendor": vendor, "category": category,
                     "amount": f"{amount:.2f}"})

    for year, month in MONTHS:
        add(date(year, month, 1), "Koramangala Workspace LLP", "Rent", 85000.00)
        # Software subscriptions
        add(date(year, month, 3), "CloudNest Hosting", "Software", _amt(12400, 900))
        add(date(year, month, 5), "Pixelboard Design Suite", "Software", 4200.00)
        add(date(year, month, 5), "TeamChat Pro", "Software", 2950.00)
        add(date(year, month, 7), "LedgerLite Accounting", "Software", 1800.00)
        # Utilities
        add(_day(year, month, 8, 12), "City Power Board", "Utilities", _amt(9800 if month < 4 else 13200, 900))
        add(date(year, month, 10), "FibreLink Broadband", "Utilities", 2360.00)
        add(_day(year, month, 12, 16), "AquaServe Water", "Utilities", _amt(900, 120))
        # Travel: many small cab rides, occasional flights and hotels
        rides = 14 if month != 6 else 8
        for _ in range(rides):
            add(_day(year, month), "Metro Cabs", "Travel", _amt(420, 160))
        if month in (2, 4, 5):
            add(_day(year, month), "SkyJet Airlines", "Travel", _amt(11800, 2500))
            add(_day(year, month), "Stayinn Hotels", "Travel", _amt(7400, 1500))
        if month == 5:
            add(_day(year, month, 18, 24), "SkyJet Airlines", "Travel", _amt(14600, 1800))
        # Meals
        for _ in range(int(rng.integers(8, 13))):
            add(_day(year, month), "Brew & Bite Cafe", "Meals", _amt(640, 220))
        if month in (3, 6):
            add(_day(year, month, 20, 28), "Spice Route Caterers", "Meals", _amt(9200, 800))
        # Office supplies
        for _ in range(int(rng.integers(1, 4))):
            add(_day(year, month), "PaperTrail Stationers", "Office Supplies", _amt(1450, 500))
        if month == 6:
            add(date(year, month, 17), "TechKart Electronics", "Office Supplies", 78500.00)
        # Marketing: steady social ads, a campaign in June
        add(_day(year, month, 1, 5), "AdReach Media", "Marketing", _amt(15000, 1500))
        if month == 6:
            add(date(year, month, 9), "AdReach Media", "Marketing", 42000.00)
            add(date(year, month, 22), "PrintHouse Signage", "Marketing", _amt(8600, 400))
        # Quarterly accountant fee
        if month in (3, 6):
            add(_day(year, month, 25, 28), "Mehta & Rao Chartered Accountants", "Professional Fees", 25000.00)

    rows.sort(key=lambda r: r["date"])
    return rows


def main() -> None:
    rows = generate()
    OUT.parent.mkdir(exist_ok=True)
    with OUT.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["date", "vendor", "category", "amount"])
        writer.writeheader()
        writer.writerows(rows)
    print(f"wrote {OUT} ({len(rows)} rows)")


if __name__ == "__main__":
    main()
