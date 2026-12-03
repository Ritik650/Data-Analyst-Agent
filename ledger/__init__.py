"""Expense-ledger report template.

Ledger CSV (date, vendor, category, amount) -> monthly expense report: totals by
category and vendor, month-on-month change, largest transactions. Figures are
computed by fixed code in the sandbox; the critic recomputes every one of them
independently and checks every number in the commentary.
"""
