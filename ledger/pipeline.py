"""Expense-ledger report template: ledger file -> verified monthly expense report.

    load + normalise ledger -> fixed analysis code in the sandbox -> critic recomputes
    every table figure (csv + Decimal) -> commentary per section (Gemini, or rule-based
    with use_llm=False) -> critic checks every number in the commentary -> payload

Unlike the open-ended pipeline, the figures here never come from LLM-written code:
an expense report has a fixed shape, so the analysis is fixed, tested code. The LLM
only writes the commentary, and the critic holds it to the sandbox output.
"""
from __future__ import annotations

import json
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from agents import critic
from ledger.normalize import LedgerError, load_ledger
from sandbox.executor import run_code

SCRIPT_PATH = Path(__file__).with_name("sandbox_analysis.py")
TABLES_MARKER = "__LEDGER_TABLES__"
SECTION_RE = re.compile(r"^=== (\w+) ===$", re.MULTILINE)
CHART_FOR_SECTION = {"categories": "chart_1.png", "vendors": "chart_2.png", "trend": "chart_3.png"}
SECTION_TITLES = {"categories": "Spend by category", "vendors": "Spend by vendor",
                  "trend": "Month-on-month trend", "largest": "Largest transactions"}

StatusCallback = Callable[[str, int], None]


def month_label(month: str) -> str:
    return datetime.strptime(month, "%Y-%m").strftime("%B %Y")


def build_code(month: str, top_n: int) -> str:
    return (SCRIPT_PATH.read_text(encoding="utf-8")
            .replace("__REPORT_MONTH__", month)
            .replace("__TOP_N__", str(top_n)))


def parse_output(stdout: str) -> tuple[dict, str, dict[str, str]]:
    """Split sandbox stdout into (tables JSON, readable text, readable text per section)."""
    lines = stdout.splitlines()
    tables_line = next((ln for ln in lines if ln.startswith(TABLES_MARKER)), None)
    if tables_line is None:
        raise RuntimeError("Ledger analysis printed no tables (output truncated or script changed).")
    tables = json.loads(tables_line[len(TABLES_MARKER):])
    readable = "\n".join(ln for ln in lines if not ln.startswith(TABLES_MARKER))
    parts = SECTION_RE.split(readable)
    sections = {parts[i]: parts[i + 1].strip() for i in range(1, len(parts) - 1, 2)}
    return tables, readable, sections


def section_questions(month: str, prev_month: str) -> dict[str, str]:
    m, p = month_label(month), month_label(prev_month)
    return {
        "categories": f"Which expense categories drove spending in {m}, and how did each change from {p}?",
        "vendors": f"Which vendors were paid the most in {m}, and what changed from {p}?",
        "trend": f"How has total monthly spend moved over the months shown, up to {m}?",
        "largest": f"What were the largest individual transactions in {m}?",
    }


# --- rule-based commentary (no LLM) ------------------------------------------------------


def _fmt(x: float) -> str:
    return f"{x:,.2f}"


def _move(change: float, change_pct: float | None, against: str) -> str:
    if change_pct is None:
        return "new this month" if change else f"no spend in either month vs {against}"
    if change == 0:
        return f"unchanged from {against}"
    return f"{'up' if change > 0 else 'down'} {abs(change_pct):.2f}% ({_fmt(abs(change))}) from {against}"


def _short_date(iso: str) -> str:
    return datetime.strptime(iso, "%Y-%m-%d").strftime("%d %b %Y").lstrip("0")


def top_vendor_share(tables: dict) -> float:
    return round(sum(r["share_pct"] or 0 for r in tables["by_vendor"] if not r.get("is_rollup")), 2)


def rule_based_commentary(tables: dict) -> tuple[dict[str, str], dict]:
    t = tables["totals"]
    m, p = month_label(t["month"]), month_label(t["prev_month"])
    cats, vendors = tables["by_category"], [v for v in tables["by_vendor"] if not v.get("is_rollup")]
    top_cat, top_vendor, biggest = cats[0], vendors[0], tables["largest"][0]
    ups = [c for c in cats if c["change"] > 0]
    downs = [c for c in cats if c["change"] < 0]

    category_text = (f"{top_cat['name']} was the largest category at {_fmt(top_cat['amount'])}, "
                     f"{top_cat['share_pct']:.2f}% of {m} spend, "
                     f"{_move(top_cat['change'], top_cat['change_pct'], p)}.")
    if ups:
        up = max(ups, key=lambda c: c["change"])
        category_text += f" The biggest increase was {up['name']}, up {_fmt(up['change'])}."
    if downs:
        down = min(downs, key=lambda c: c["change"])
        category_text += f" The biggest decrease was {down['name']}, down {_fmt(abs(down['change']))}."

    vendor_text = (f"{top_vendor['name']} was paid the most in {m}: {_fmt(top_vendor['amount'])}, "
                   f"{top_vendor['share_pct']:.2f}% of spend. Together the top {len(vendors)} vendors "
                   f"account for {top_vendor_share(tables):.2f}% of the month's spend.")

    trend = tables["trend"]
    latest, peak = trend[-1], max(trend, key=lambda r: r["total"])
    trend_text = f"Spend in {m} was {_fmt(latest['total'])}"
    if latest["change_pct"] is not None:
        direction = "up" if latest["change_pct"] > 0 else "down"
        trend_text += f", {direction} {abs(latest['change_pct']):.2f}% on the previous month"
    if peak is latest:
        trend_text += f", the highest month of the {len(trend)} shown."
    else:
        trend_text += (f". The highest month in the period was {month_label(peak['month'])} "
                       f"at {_fmt(peak['total'])}.")

    largest_text = (f"The largest transaction was {_fmt(biggest['amount'])} to {biggest['vendor']} "
                    f"({biggest['category']}) on {_short_date(biggest['date'])}, "
                    f"{biggest['share_pct']:.2f}% of the month's spend.")

    summary = (f"Total spend for {m} was {_fmt(t['total'])} across {t['transactions']} transactions, "
               f"{_move(t['change'], t['change_pct'], p)}. {top_cat['name']} was the largest category "
               f"({top_cat['share_pct']:.2f}% of spend) and {top_vendor['name']} the largest vendor "
               f"({_fmt(top_vendor['amount'])}). The largest single payment was "
               f"{_fmt(biggest['amount'])} to {biggest['vendor']}.")
    recommendations = []
    if ups:
        up = max(ups, key=lambda c: c["change"])
        recommendations.append(f"Review the {up['name']} increase of {_fmt(up['change'])} against budget.")
    # One-off payments to vendors not paid last month are the ones worth checking first.
    new_vendors = {v["name"] for v in vendors if v["prev_amount"] == 0}
    one_off = next((r for r in tables["largest"] if r["vendor"] in new_vendors), None)
    if one_off:
        recommendations.append(f"Confirm the {_fmt(one_off['amount'])} payment to {one_off['vendor']} "
                               f"on {_short_date(one_off['date'])} (not paid in {p}) has an approved invoice.")
    new_categories = [c for c in cats if c["change_pct"] is None and c["amount"]]
    for c in new_categories[:1]:
        recommendations.append(f"{c['name']} ({_fmt(c['amount'])}) had no spend in {p}; "
                               "check it is coded to the right month.")
    texts = {"categories": category_text, "vendors": vendor_text,
             "trend": trend_text, "largest": largest_text}
    return texts, {"executive_summary": summary, "recommendations": recommendations}


# --- pipeline ----------------------------------------------------------------------------


def run_ledger_report(ledger_path: str | Path, month: str | None = None, *, use_llm: bool = True,
                      top_n: int = 10, currency: str | None = None,
                      dataset_name: str | None = None,
                      status_cb: StatusCallback | None = None,
                      sheet: str | None = None) -> dict:
    """Build the monthly expense report payload for ``month`` (default: latest month).

    ``sheet`` picks the sheet of an Excel workbook; by default the sheet with the ledger
    columns is found."""
    notify = status_cb or (lambda stage, progress: None)
    ledger_path = Path(ledger_path)

    notify("Reading ledger", 5)
    ledger = load_ledger(ledger_path, sheet=sheet)
    if ledger.sheet:
        notify(f"Reading ledger: sheet '{ledger.sheet}'", 6)
    months = ledger.months
    month = month or months[-1]
    if not re.fullmatch(r"\d{4}-\d{2}", month) or month not in months:
        raise LedgerError(f"Month {month!r} has no transactions. Months in the ledger: "
                          f"{months[0]} to {months[-1]}.")

    with tempfile.TemporaryDirectory(prefix="ledger_") as tmp:
        clean_csv = Path(tmp) / "ledger.csv"
        ledger.write_clean_csv(clean_csv)

        notify("Computing figures in the sandbox", 20)
        execution = run_code(build_code(month, top_n), clean_csv)
        if not execution.success:
            raise RuntimeError(f"Ledger analysis failed in the sandbox:\n{execution.error}")
        tables, readable, sections = parse_output(execution.stdout)

        notify("Recomputing every figure independently", 40)
        figure_check = critic.check_ledger_figures(tables, clean_csv)

    prev_month = tables["totals"]["prev_month"]
    questions = section_questions(month, prev_month)
    charts = {c["filename"]: c for c in execution.charts}

    rule_texts, rule_summary = rule_based_commentary(tables)
    report_sections = []
    for i, key in enumerate(("categories", "vendors", "trend", "largest")):
        notify(f"Writing commentary: {SECTION_TITLES[key].lower()}", 50 + 8 * i)
        if use_llm:
            text, grounding = critic.grounded_insight(questions[key], sections[key])
        else:
            text = rule_texts[key]
            grounding = critic.verify(text, sections[key], exempt_text=questions[key])
        report_sections.append({
            "key": key, "title": SECTION_TITLES[key], "question": questions[key],
            "commentary": text, "grounding": grounding.to_dict(),
            "chart": charts.get(CHART_FOR_SECTION.get(key, "")),
        })

    notify("Writing executive summary", 85)
    problem = (f"Monthly expense report for {month_label(month)}: totals by category and vendor, "
               f"change from {month_label(prev_month)}, and the largest transactions. "
               "Point out anything a finance team should review.")
    if use_llm:
        summary, summary_grounding = critic.grounded_summary(
            problem, [s["commentary"] for s in report_sections], readable)
    else:
        summary = rule_summary
        summary_grounding = critic.verify(
            summary["executive_summary"] + "\n" + "\n".join(summary["recommendations"]),
            readable + "\n" + "\n".join(rule_texts.values()), exempt_text=problem)

    claims_total = summary_grounding.total_claims + sum(s["grounding"]["total_claims"] for s in report_sections)
    claims_grounded = summary_grounding.grounded_claims + sum(
        s["grounding"]["grounded_claims"] for s in report_sections)
    fc = figure_check.to_dict()
    notify("Assembling report", 95)
    return {
        "template": "ledger",
        "title": f"Monthly Expense Report: {month_label(month)}",
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "currency": currency,
        "month": month,
        "month_label": month_label(month),
        "prev_month": prev_month,
        "prev_month_label": month_label(prev_month),
        "dataset": {
            "filename": dataset_name or ledger_path.name,
            "sheet": ledger.sheet,
            "rows": ledger.source_rows,
            "used_rows": int(len(ledger.df)),
            "skipped_count": len(ledger.skipped),
            "skipped": ledger.skipped[:20],
            "first_month": months[0],
            "last_month": months[-1],
        },
        "tables": tables,
        "sections": report_sections,
        "executive_summary": summary["executive_summary"],
        "recommendations": summary["recommendations"],
        "summary_grounding": summary_grounding.to_dict(),
        "figure_check": fc,
        "commentary_source": "Gemini" if use_llm else "rule-based",
        "sandbox_output": readable,
        "metrics": {
            "figures_total": fc["figures_total"],
            "figures_verified": fc["figures_verified"],
            "checks_total": len(fc["checks"]),
            "checks_passed": sum(1 for c in fc["checks"] if c["passed"]),
            "claims_total": claims_total,
            "claims_grounded": claims_grounded,
            "grounding_accuracy": round(claims_grounded / claims_total, 4) if claims_total else 1.0,
        },
    }
