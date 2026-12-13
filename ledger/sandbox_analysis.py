"""Monthly expense analysis, executed INSIDE the sandbox. Never imported by the app.

ledger/pipeline.py reads this file as text, fills in the two placeholders and runs it
with sandbox.executor.run_code. Like any sandboxed code it gets `df` (the cleaned
ledger: date, vendor, category, amount), `pd`, `np` and `plt` pre-loaded.

Output contract:
  - readable "label = value" lines, grouped under "=== <section> ===" headers. These
    are what the commentary may quote and what the critic checks it against.
  - one line starting with "__LEDGER_TABLES__" followed by JSON with every table
    figure. The critic recomputes all of them independently.
"""
import json

REPORT_MONTH = "__REPORT_MONTH__"
TOP_N = int("__TOP_N__")
TREND_MONTHS = 12

df["date"] = pd.to_datetime(df["date"], format="%Y-%m-%d")
df["month"] = df["date"].dt.strftime("%Y-%m")
df["amount"] = df["amount"].astype(float)

prev_month = str(pd.Period(REPORT_MONTH, freq="M") - 1)
cur = df[df["month"] == REPORT_MONTH]
prev = df[df["month"] == prev_month]
total = round(float(cur["amount"].sum()), 2)
prev_total = round(float(prev["amount"].sum()), 2)


def money(x):
    return round(float(x), 2)


def pct_change(now, before):
    return None if before == 0 else round((now - before) / abs(before) * 100, 2)


def share(x):
    return None if total == 0 else round(x / total * 100, 2)


def p2(value):
    return "n/a" if value is None else f"{value:.2f}"


def describe_change(change, change_pct):
    if change_pct is None:
        return "new this month" if change else "no spend in either month"
    if change == 0:
        return "unchanged"
    direction = "up" if change > 0 else "down"
    return f"{direction} {abs(change):.2f} ({abs(change_pct):.2f}%)"


def compare(column, limit=None):
    """Rows for each value of `column`: this month vs last month, biggest first."""
    now = cur.groupby(column)["amount"].sum()
    before = prev.groupby(column)["amount"].sum()
    names = sorted(set(now.index) | set(before.index), key=lambda n: (-now.get(n, 0.0), n))
    rows = []
    for name in names:
        a, b = money(now.get(name, 0.0)), money(before.get(name, 0.0))
        rows.append({"name": name, "amount": a, "prev_amount": b, "change": money(a - b),
                     "change_pct": pct_change(a, b), "share_pct": share(a)})
    if limit is not None and len(rows) > limit:
        kept, rest = rows[:limit], rows[limit:]
        a = money(sum(r["amount"] for r in rest))
        b = money(sum(r["prev_amount"] for r in rest))
        kept.append({"name": f"All other vendors ({len(rest)})", "amount": a, "prev_amount": b,
                     "change": money(a - b), "change_pct": pct_change(a, b), "share_pct": share(a),
                     "is_rollup": True, "rolled_up": len(rest)})
        rows = kept
    return rows


change = money(total - prev_total)
totals = {"month": REPORT_MONTH, "prev_month": prev_month, "total": total,
          "prev_total": prev_total, "change": change, "change_pct": pct_change(total, prev_total),
          "transactions": int(len(cur)), "prev_transactions": int(len(prev))}
by_category = compare("category")
by_vendor = compare("vendor", limit=TOP_N)

first = max(pd.Period(df["month"].min(), freq="M"), pd.Period(REPORT_MONTH, freq="M") - (TREND_MONTHS - 1))
monthly = df.groupby("month")["amount"].sum()
trend, before = [], None
for period in pd.period_range(first, REPORT_MONTH, freq="M"):
    value = money(monthly.get(str(period), 0.0))
    trend.append({"month": str(period), "total": value,
                  "change_pct": None if before is None else pct_change(value, before)})
    before = value

largest = [
    {"date": r.date.strftime("%Y-%m-%d"), "vendor": r.vendor, "category": r.category,
     "amount": money(r.amount), "share_pct": share(r.amount)}
    for r in cur.sort_values(["amount", "date"], ascending=[False, True]).head(TOP_N).itertuples()
]

# --- readable output ---------------------------------------------------------------
print("=== totals ===")
print(f"report_month = {REPORT_MONTH}")
print(f"previous_month = {prev_month}")
print(f"total_spend[{REPORT_MONTH}] = {total:.2f}")
print(f"total_spend[{prev_month}] = {prev_total:.2f}")
print(f"total_change = {describe_change(change, totals['change_pct'])}")
print(f"transactions[{REPORT_MONTH}] = {len(cur)}")
print(f"transactions[{prev_month}] = {len(prev)}")

print("=== categories ===")
for r in by_category:
    print(f"category[{r['name']}]: {REPORT_MONTH} = {r['amount']:.2f} | {prev_month} = {r['prev_amount']:.2f}"
          f" | {describe_change(r['change'], r['change_pct'])} | share = {p2(r['share_pct'])}%")

print("=== vendors ===")
for r in by_vendor:
    print(f"vendor[{r['name']}]: {REPORT_MONTH} = {r['amount']:.2f} | {prev_month} = {r['prev_amount']:.2f}"
          f" | {describe_change(r['change'], r['change_pct'])} | share = {p2(r['share_pct'])}%")
named_vendors = [r for r in by_vendor if not r.get("is_rollup")]
top_vendor_share = round(sum(r["share_pct"] or 0 for r in named_vendors), 2)
print(f"top_vendors_share ({len(named_vendors)} vendors) = {top_vendor_share:.2f}%")

print("=== trend ===")
for r in trend:
    move = ""
    if r["change_pct"] is not None:
        direction = "up" if r["change_pct"] > 0 else ("down" if r["change_pct"] < 0 else "unchanged")
        move = f" | {direction} {abs(r['change_pct']):.2f}% on previous month"
    print(f"monthly_total[{r['month']}] = {r['total']:.2f}{move}")
peak = max(trend, key=lambda r: r["total"])
print(f"highest_month = {peak['month']} ({peak['total']:.2f})")

print("=== largest ===")
for i, r in enumerate(largest, start=1):
    print(f"largest[{i}]: {r['date']} | {r['vendor']} | {r['category']} | {r['amount']:.2f} | share = {p2(r['share_pct'])}%")

# --- charts ----------------------------------------------------------------------------
NAVY, GREY = "#2c5f78", "#b8c4cc"

cats = by_category[::-1]
y = np.arange(len(cats))
fig, ax = plt.subplots(figsize=(8, max(2.5, 0.42 * len(cats) + 1)))
ax.barh(y + 0.2, [r["amount"] for r in cats], height=0.4, color=NAVY, label=REPORT_MONTH)
ax.barh(y - 0.2, [r["prev_amount"] for r in cats], height=0.4, color=GREY, label=prev_month)
ax.set_yticks(y)
ax.set_yticklabels([r["name"] for r in cats])
ax.set_title(f"Spend by category: {REPORT_MONTH} vs {prev_month}")
ax.set_xlabel("Amount")
ax.legend(loc="lower right")
plt.savefig("chart_1.png", dpi=120, bbox_inches="tight")
plt.close()

vend = [r for r in by_vendor if not r.get("is_rollup")][::-1]
fig, ax = plt.subplots(figsize=(8, max(2.5, 0.38 * len(vend) + 1)))
ax.barh([r["name"] for r in vend], [r["amount"] for r in vend], color=NAVY)
ax.set_title(f"Top vendors by spend: {REPORT_MONTH}")
ax.set_xlabel("Amount")
plt.savefig("chart_2.png", dpi=120, bbox_inches="tight")
plt.close()

fig, ax = plt.subplots(figsize=(8, 3.2))
ax.bar([r["month"] for r in trend], [r["total"] for r in trend],
       color=[NAVY if r["month"] == REPORT_MONTH else GREY for r in trend])
ax.set_title("Total spend by month")
ax.set_ylabel("Amount")
plt.xticks(rotation=45 if len(trend) > 6 else 0)
plt.savefig("chart_3.png", dpi=120, bbox_inches="tight")
plt.close()

print("__LEDGER_TABLES__" + json.dumps({
    "totals": totals, "by_category": by_category, "by_vendor": by_vendor,
    "trend": trend, "largest": largest,
}))
