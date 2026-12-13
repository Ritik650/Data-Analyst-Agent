"""Command line: build a monthly expense report from a ledger CSV.

    python -m ledger examples/sample_ledger.csv                      # latest month, Gemini commentary
    python -m ledger ledger.csv --month 2026-05 --currency INR
    python -m ledger ledger.csv --no-llm                             # rule-based commentary, no API key
    python -m ledger ledger.csv --out results/june                   # writes june.html (+ june.pdf)

PDF output needs WeasyPrint's system libraries (present in the worker Docker image).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ledger.normalize import LedgerError
from ledger.pipeline import run_ledger_report
from report.generate_report import render_ledger_html, render_pdf


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ledger", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("ledger", type=Path, help="CSV or Excel file with date, vendor, category, amount")
    parser.add_argument("--month", help="report month as YYYY-MM (default: latest month in the ledger)")
    parser.add_argument("--sheet", help="Excel sheet to read (default: the sheet with the ledger columns)")
    parser.add_argument("--currency", help="currency label shown in the report, e.g. INR")
    parser.add_argument("--top", type=int, default=10, help="vendors / transactions to list (default 10)")
    parser.add_argument("--no-llm", action="store_true", help="rule-based commentary instead of Gemini")
    parser.add_argument("--out", type=Path, help="output path without extension (default: results/expense_report_<month>)")
    parser.add_argument("--json", action="store_true", help="also write the report payload as JSON")
    args = parser.parse_args(argv)

    try:
        payload = run_ledger_report(args.ledger, args.month, use_llm=not args.no_llm, top_n=args.top,
                                    currency=args.currency, sheet=args.sheet,
                                    status_cb=lambda stage, pct: print(f"  [{pct:3d}%] {stage}", file=sys.stderr))
    except LedgerError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    out = args.out or Path("results") / f"expense_report_{payload['month']}"
    out.parent.mkdir(parents=True, exist_ok=True)
    html = render_ledger_html(payload)
    out.with_suffix(".html").write_text(html, encoding="utf-8")
    written = [out.with_suffix(".html")]
    pdf = render_pdf(html)
    if pdf:
        out.with_suffix(".pdf").write_bytes(pdf)
        written.append(out.with_suffix(".pdf"))
    if args.json:
        slim = {k: v for k, v in payload.items() if k != "sections"}
        slim["sections"] = [{k: v for k, v in s.items() if k != "chart"} for s in payload["sections"]]
        out.with_suffix(".json").write_text(json.dumps(slim, indent=2), encoding="utf-8")
        written.append(out.with_suffix(".json"))

    m = payload["metrics"]
    print(f"{payload['title']}: figures verified {m['figures_verified']}/{m['figures_total']}, "
          f"reconciliation checks {m['checks_passed']}/{m['checks_total']}, "
          f"commentary numbers grounded {m['claims_grounded']}/{m['claims_total']} "
          f"({payload['commentary_source']})")
    for problem in payload["figure_check"]["mismatches"]:
        print(f"  MISMATCH {problem}")
    print("wrote " + ", ".join(str(p) for p in written) + ("" if pdf else "  (no PDF: WeasyPrint unavailable)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
