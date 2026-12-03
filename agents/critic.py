"""Critic agent: grounding validation.

Every numeric claim in generated prose must be traceable to the actual sandbox
stdout. Ungrounded claims trigger a regeneration; persistent offenders are
flagged in the report. This is the core differentiator of the project.
"""
from __future__ import annotations

import csv
import re
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

import config
from agents import llm

# Matches 1,234.56 / -3.4 / $1,200 / 45% / 0.05 — not parts of words/identifiers.
NUMBER_RE = re.compile(r"(?<![\w.])-?\$?\d[\d,]*(?:\.\d+)?%?(?![\w])")

INSIGHT_SYSTEM = """You write findings for an analytical report.

Rules:
- Use ONLY numbers that literally appear in the provided code output. You may
  round to at most 2 decimal places, but never invent, extrapolate, or compute
  new numbers.
- 2-4 sentences, plain professional prose, directly answering the question.
- If the output contains no relevant numbers, describe the qualitative pattern
  without fabricating figures."""

SUMMARY_SYSTEM = """You write the executive summary and recommendations for an
analytical report.

Rules:
- Every number you cite must literally appear in the provided verified findings
  or code outputs (rounding to <=2 decimals is allowed; inventing numbers is not).
- Executive summary: one tight paragraph answering the original problem statement.
- Recommendations: 3-5 specific, actionable items tied to the findings."""

SUMMARY_SCHEMA = {
    "type": "object",
    "properties": {
        "executive_summary": {"type": "string"},
        "recommendations": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["executive_summary", "recommendations"],
    "additionalProperties": False,
}


@dataclass
class GroundingResult:
    total_claims: int = 0
    grounded_claims: int = 0
    ungrounded: list[str] = field(default_factory=list)

    @property
    def is_grounded(self) -> bool:
        return not self.ungrounded

    @property
    def accuracy(self) -> float:
        return 1.0 if self.total_claims == 0 else self.grounded_claims / self.total_claims

    def to_dict(self) -> dict:
        return {
            "total_claims": self.total_claims,
            "grounded_claims": self.grounded_claims,
            "ungrounded": self.ungrounded,
            "accuracy": round(self.accuracy, 4),
        }


def _to_float(token: str) -> float:
    return float(token.replace("$", "").replace(",", "").replace("%", ""))


def extract_numbers(text: str) -> list[str]:
    return NUMBER_RE.findall(text)


def _decimals(token: str) -> int:
    cleaned = token.replace("$", "").replace(",", "").replace("%", "")
    return len(cleaned.split(".")[1]) if "." in cleaned else 0


def _matches(claim: float, source: float, claim_decimals: int, claim_is_percent: bool = False) -> bool:
    # % <-> fraction forms: "23.5%" may quote 0.235, and "0.235" may quote 23.5(%).
    # Only in that direction: a plain 999.99 must not "match" 10.00 via 9.9999.
    if claim_is_percent:
        candidates = (claim, claim / 100.0)
    elif abs(claim) <= 1:
        candidates = (claim, claim * 100.0)
    else:
        candidates = (claim,)
    for candidate in candidates:
        if candidate == source:
            return True
        if round(source, claim_decimals) == candidate:  # rounded quote of source
            return True
        if source != 0 and abs(candidate - source) / abs(source) < 0.005:
            return True
    return False


def verify(claim_text: str, source_text: str, exempt_text: str = "") -> GroundingResult:
    """Check that every number in ``claim_text`` is traceable to ``source_text``."""
    source_numbers = [_to_float(t) for t in extract_numbers(source_text)]
    exempt_numbers = {_to_float(t) for t in extract_numbers(exempt_text)}
    result = GroundingResult()

    for token in extract_numbers(claim_text):
        value = _to_float(token)
        # ordinals / list positions / numbers quoted from the question itself
        if value in exempt_numbers or (value == int(value) and abs(value) <= 12):
            continue
        result.total_claims += 1
        if any(_matches(value, s, _decimals(token), token.endswith("%")) for s in source_numbers):
            result.grounded_claims += 1
        else:
            result.ungrounded.append(token)
    return result


def _regenerate_until_grounded(system: str, user: str, source_text: str,
                               exempt_text: str) -> tuple[str, GroundingResult]:
    text = llm.complete(system, user)
    grounding = verify(text, source_text, exempt_text)
    attempt = 0
    while not grounding.is_grounded and attempt < config.MAX_CRITIC_RETRIES:
        attempt += 1
        feedback = (
            f"{user}\n\nYour previous answer contained numbers that do NOT appear in the "
            f"code output: {', '.join(grounding.ungrounded)}.\n"
            f"PREVIOUS ANSWER:\n{text}\n\n"
            "Rewrite it using only numbers that literally appear in the code output."
        )
        text = llm.complete(system, feedback)
        grounding = verify(text, source_text, exempt_text)
    return text, grounding


def grounded_insight(question: str, stdout: str) -> tuple[str, GroundingResult]:
    """Write a finding for one plan step and verify it against the sandbox stdout."""
    user = f"QUESTION: {question}\n\nCODE OUTPUT:\n{stdout}\n\nWrite the finding."
    return _regenerate_until_grounded(INSIGHT_SYSTEM, user, stdout, exempt_text=question)


def grounded_summary(problem_statement: str, insights: list[str],
                     all_stdout: str) -> tuple[dict, GroundingResult]:
    """Executive summary + recommendations, verified against all execution output."""
    user = (
        f"PROBLEM STATEMENT:\n{problem_statement}\n\n"
        f"VERIFIED FINDINGS:\n" + "\n".join(f"- {i}" for i in insights) +
        f"\n\nFULL CODE OUTPUTS:\n{all_stdout[:15000]}\n\nWrite the summary."
    )
    source = all_stdout + "\n" + "\n".join(insights)
    summary = llm.complete_json(SUMMARY_SYSTEM, user, SUMMARY_SCHEMA)
    text_blob = summary["executive_summary"] + "\n" + "\n".join(summary["recommendations"])
    grounding = verify(text_blob, source, exempt_text=problem_statement)

    attempt = 0
    while not grounding.is_grounded and attempt < config.MAX_CRITIC_RETRIES:
        attempt += 1
        summary = llm.complete_json(
            SUMMARY_SYSTEM,
            user + (
                f"\n\nYour previous draft cited numbers not present in the findings/outputs: "
                f"{', '.join(grounding.ungrounded)}. Use only numbers that literally appear."
            ),
            SUMMARY_SCHEMA,
        )
        text_blob = summary["executive_summary"] + "\n" + "\n".join(summary["recommendations"])
        grounding = verify(text_blob, source, exempt_text=problem_statement)
    return summary, grounding


# --- expense-ledger template: independent check of every table figure -------------------

CENT = Decimal("0.005")
PCT_TOLERANCE = Decimal("0.01")


@dataclass
class FigureCheck:
    """Result of recomputing the ledger report's table figures from the raw ledger."""
    figures_total: int = 0
    figures_verified: int = 0
    mismatches: list[str] = field(default_factory=list)
    checks: list[dict] = field(default_factory=list)  # [{"name", "passed", "detail"}]

    @property
    def all_verified(self) -> bool:
        return not self.mismatches and all(c["passed"] for c in self.checks)

    def to_dict(self) -> dict:
        return {"figures_total": self.figures_total, "figures_verified": self.figures_verified,
                "mismatches": self.mismatches, "checks": self.checks,
                "all_verified": self.all_verified}


def _dec(value) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def _pct(now: Decimal, before: Decimal) -> Decimal | None:
    return None if before == 0 else (now - before) / abs(before) * 100


def check_ledger_figures(tables: dict, ledger_csv: str | Path) -> FigureCheck:
    """Recompute every figure in the ledger report from the cleaned ledger CSV and
    reconcile the tables against each other.

    Deliberately a separate code path from the sandboxed analysis: the csv module and
    Decimal arithmetic instead of pandas floats. A figure only counts as verified when
    both paths agree to the cent (percentages to 0.01).
    """
    month_total: dict[str, Decimal] = defaultdict(Decimal)
    month_count: dict[str, int] = defaultdict(int)
    grouped = {"category": defaultdict(Decimal), "vendor": defaultdict(Decimal)}
    transactions: dict[str, list[tuple]] = defaultdict(list)
    with open(ledger_csv, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            month, amount = row["date"][:7], Decimal(row["amount"])
            month_total[month] += amount
            month_count[month] += 1
            grouped["category"][(month, row["category"])] += amount
            grouped["vendor"][(month, row["vendor"])] += amount
            transactions[month].append((row["date"], row["vendor"], row["category"], amount))

    totals = tables["totals"]
    m, p = totals["month"], totals["prev_month"]
    total, prev_total = month_total[m], month_total[p]
    result = FigureCheck()

    def record(label: str, ok: bool, reported, expected) -> None:
        result.figures_total += 1
        if ok:
            result.figures_verified += 1
        else:
            shown = "n/a" if expected is None else (f"{expected:.2f}" if isinstance(expected, Decimal) else expected)
            result.mismatches.append(f"{label}: report says {reported}, ledger gives {shown}")

    def money(label: str, reported, expected: Decimal) -> None:
        got = _dec(reported)
        record(label, got is not None and abs(got - expected) < CENT, reported, expected)

    def pct(label: str, reported, expected: Decimal | None) -> None:
        got = _dec(reported)
        ok = (got is None and expected is None) or (
            got is not None and expected is not None and abs(got - expected) <= PCT_TOLERANCE)
        record(label, ok, reported, expected)

    def count(label: str, reported, expected: int) -> None:
        record(label, reported == expected, reported, expected)

    # Headline figures
    money("total spend", totals["total"], total)
    money("previous month total", totals["prev_total"], prev_total)
    money("change in total", totals["change"], total - prev_total)
    pct("change in total (%)", totals["change_pct"], _pct(total, prev_total))
    count("transactions", totals["transactions"], month_count[m])
    count("previous month transactions", totals["prev_transactions"], month_count[p])

    # Category and vendor tables
    for kind, table in (("category", tables["by_category"]), ("vendor", tables["by_vendor"])):
        sums = grouped[kind]
        listed_now = listed_before = Decimal(0)
        listed_names = set()
        for row in table:
            if row.get("is_rollup"):
                continue
            name = row["name"]
            listed_names.add(name)
            now, before = sums[(m, name)], sums[(p, name)]
            listed_now += now
            listed_before += before
            money(f"{kind} {name}", row["amount"], now)
            money(f"{kind} {name} (previous month)", row["prev_amount"], before)
            money(f"{kind} {name} change", row["change"], now - before)
            pct(f"{kind} {name} change (%)", row["change_pct"], _pct(now, before))
            pct(f"{kind} {name} share", row["share_pct"], now / total * 100 if total else None)
        for row in table:
            if row.get("is_rollup"):
                now, before = total - listed_now, prev_total - listed_before
                money("all other vendors", row["amount"], now)
                money("all other vendors (previous month)", row["prev_amount"], before)
                money("all other vendors change", row["change"], now - before)
                pct("all other vendors change (%)", row["change_pct"], _pct(now, before))
                pct("all other vendors share", row["share_pct"], now / total * 100 if total else None)
        if kind == "category":
            expected_names = {name for (month, name) in sums if month in (m, p)}
            missing = sorted(expected_names - listed_names)
            for name in missing:
                result.mismatches.append(f"category {name} has spend but is missing from the table")

    # Monthly trend
    trend = tables["trend"]
    for i, row in enumerate(trend):
        money(f"monthly total {row['month']}", row["total"], month_total[row["month"]])
        if i > 0:
            pct(f"monthly change {row['month']} (%)", row["change_pct"],
                _pct(month_total[row["month"]], month_total[trend[i - 1]["month"]]))

    # Largest transactions: the amounts must be the month's top-N, and each row a real entry
    top_amounts = sorted((t[3] for t in transactions[m]), reverse=True)[: len(tables["largest"])]
    real_rows = {(d, v, c, a) for d, v, c, a in transactions[m]}
    for i, row in enumerate(tables["largest"]):
        money(f"largest transaction #{i + 1}", row["amount"], top_amounts[i] if i < len(top_amounts) else Decimal(0))
        pct(f"largest transaction #{i + 1} share", row["share_pct"],
            _dec(row["amount"]) / total * 100 if total else None)
        if (row["date"], row["vendor"], row["category"], _dec(row["amount"])) not in real_rows:
            result.mismatches.append(f"largest transaction #{i + 1} ({row['vendor']}, {row['date']}) "
                                     "is not a row in the ledger")

    # Reconciliation: the tables must tie out with each other
    def tie_out(name: str, parts: Decimal, whole: Decimal) -> None:
        ok = abs(parts - whole) < CENT
        result.checks.append({"name": name, "passed": ok,
                              "detail": f"{parts:,.2f} vs {whole:,.2f}"})

    tie_out(f"Category totals add up to the {m} total",
            sum((_dec(r["amount"]) for r in tables["by_category"]), Decimal(0)), _dec(totals["total"]))
    tie_out(f"Category totals add up to the {p} total",
            sum((_dec(r["prev_amount"]) for r in tables["by_category"]), Decimal(0)), _dec(totals["prev_total"]))
    tie_out(f"Vendor totals (with the roll-up row) add up to the {m} total",
            sum((_dec(r["amount"]) for r in tables["by_vendor"]), Decimal(0)), _dec(totals["total"]))
    trend_row = next((r for r in trend if r["month"] == m), None)
    tie_out(f"Monthly trend shows the same {m} total",
            _dec(trend_row["total"]) if trend_row else Decimal(-1), _dec(totals["total"]))
    return result
