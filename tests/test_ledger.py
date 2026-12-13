"""Expense-ledger template: loading, sandboxed figures, the critic's independent check,
commentary grounding and rendering. No real LLM calls (Gemini is mocked where used)."""
import copy
from pathlib import Path

import pytest

from agents import critic, llm
from ledger.normalize import LedgerError, load_ledger
from ledger.pipeline import run_ledger_report
from report.generate_report import render_ledger_html

SAMPLE = Path(__file__).parent.parent / "examples" / "sample_ledger.csv"

SMALL_LEDGER = """date,vendor,category,amount
2026-05-03,Acme Hosting,Software,100.00
2026-05-10,Metro Cabs,Travel,50.00
2026-06-02,Acme Hosting,Software,120.00
2026-06-05,Metro Cabs,Travel,30.00
2026-06-20,Laptop World,Office Supplies,250.00
2026-06-21,Paper Co,Office Supplies,10.00
"""


@pytest.fixture(scope="module")
def small_report(tmp_path_factory):
    path = tmp_path_factory.mktemp("ledger") / "small.csv"
    path.write_text(SMALL_LEDGER, encoding="utf-8")
    return path, run_ledger_report(path, use_llm=False, top_n=2)


@pytest.fixture(scope="module")
def sample_report():
    return run_ledger_report(SAMPLE, use_llm=False, currency="INR")


def test_loader_accepts_header_aliases_and_common_formats(tmp_path):
    path = tmp_path / "bank_export.csv"
    path.write_text(
        "Txn Date,Payee,Account,Debit\n"
        "03/06/2026,Acme Hosting,Software,\"Rs 1,200.50\"\n"
        "2026-06-04,Metro Cabs,Travel,(80.00)\n"
        "not a date,Paper Co,Office Supplies,10.00\n",
        encoding="utf-8",
    )
    ledger = load_ledger(path)
    assert list(ledger.df.columns) == ["date", "vendor", "category", "amount"]
    assert ledger.df["amount"].tolist() == [1200.50, -80.00]          # (80.00) is a refund
    assert ledger.df["date"].dt.strftime("%Y-%m-%d").tolist() == ["2026-06-03", "2026-06-04"]  # day-first
    assert ledger.skipped == [{"row": 4, "reason": "unreadable date: 'not a date'"}]


def test_loader_names_missing_columns(tmp_path):
    path = tmp_path / "bad.csv"
    path.write_text("date,amount\n2026-06-01,10\n", encoding="utf-8")
    with pytest.raises(LedgerError, match="vendor, category"):
        load_ledger(path)


def test_figures_on_a_hand_checked_ledger(small_report):
    _, report = small_report
    t = report["tables"]["totals"]
    assert (t["month"], t["prev_month"]) == ("2026-06", "2026-05")
    assert (t["total"], t["prev_total"], t["change"], t["change_pct"]) == (410.0, 150.0, 260.0, 173.33)
    assert (t["transactions"], t["prev_transactions"]) == (4, 2)

    cats = {r["name"]: r for r in report["tables"]["by_category"]}
    assert cats["Office Supplies"]["amount"] == 260.0
    assert cats["Office Supplies"]["change_pct"] is None              # new this month
    assert cats["Travel"]["change"] == -20.0 and cats["Travel"]["change_pct"] == -40.0
    assert cats["Software"]["share_pct"] == 29.27

    vendors = report["tables"]["by_vendor"]                            # top_n=2 + roll-up row
    assert [v["name"] for v in vendors] == ["Laptop World", "Acme Hosting", "All other vendors (2)"]
    assert vendors[-1]["amount"] == 40.0 and vendors[-1]["prev_amount"] == 50.0

    assert [r["amount"] for r in report["tables"]["largest"]] == [250.0, 120.0]
    assert [r["total"] for r in report["tables"]["trend"]] == [150.0, 410.0]


def test_every_figure_and_commentary_number_is_verified(sample_report):
    m = sample_report["metrics"]
    assert sample_report["figure_check"]["all_verified"]
    assert m["figures_verified"] == m["figures_total"] > 100
    assert m["checks_passed"] == m["checks_total"] == 4
    assert m["claims_grounded"] == m["claims_total"] > 10
    assert {s["key"] for s in sample_report["sections"] if s["chart"]} == {"categories", "vendors", "trend"}


def test_critic_catches_a_wrong_table_figure(small_report):
    path, report = small_report
    tables = copy.deepcopy(report["tables"])
    tables["by_category"][0]["amount"] += 5.0                          # off by 5

    check = critic.check_ledger_figures(tables, _clean_copy(path))
    assert not check.all_verified
    assert any(m.startswith(f"category {tables['by_category'][0]['name']}:") for m in check.mismatches)
    assert not next(c for c in check.checks if c["name"].startswith("Category totals add up to the 2026-06"))["passed"]


def test_critic_catches_an_invented_transaction(small_report):
    path, report = small_report
    tables = copy.deepcopy(report["tables"])
    tables["largest"][1]["vendor"] = "Someone Else"
    check = critic.check_ledger_figures(tables, _clean_copy(path))
    assert any("is not a row in the ledger" in m for m in check.mismatches)


def test_llm_commentary_with_an_invented_number_is_flagged(tmp_path, monkeypatch):
    path = tmp_path / "small.csv"
    path.write_text(SMALL_LEDGER, encoding="utf-8")
    monkeypatch.setattr(llm, "complete", lambda system, user, **kw: "Spend jumped by 999.99 this month.")
    monkeypatch.setattr(llm, "complete_json", lambda system, user, schema, **kw: {
        "executive_summary": "Total spend was 410.00.", "recommendations": ["Check the 250.00 laptop."]})

    report = run_ledger_report(path, use_llm=True)
    assert report["commentary_source"] == "Gemini"
    assert all(s["grounding"]["ungrounded"] == ["999.99"] for s in report["sections"])
    assert report["summary_grounding"]["ungrounded"] == []
    assert report["figure_check"]["all_verified"]                      # tables never depend on the LLM


def test_report_month_must_have_transactions(small_report):
    path, _ = small_report
    with pytest.raises(LedgerError, match="2026-05 to 2026-06"):
        run_ledger_report(path, month="2025-12", use_llm=False)


def test_rendered_report_has_tables_checks_and_badge(sample_report):
    html = render_ledger_html(sample_report)
    assert "<title>Monthly Expense Report: June 2026</title>" in html
    assert "table figures were recomputed independently" in html
    assert "Amounts in INR" in html
    for heading in ("Spend by category", "Spend by vendor", "Month-on-month trend", "Largest transactions"):
        assert heading in html
    assert "All other vendors" in html
    assert html.count("data:image/png;base64,") == 3


def _clean_copy(path):
    """The critic reads the cleaned ledger, as the pipeline does."""
    clean = Path(str(path) + ".clean.csv")
    load_ledger(path).write_clean_csv(clean)
    return clean
