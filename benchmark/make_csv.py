"""Generate a corporate-style sales register CSV plus ground-truth figures."""
import csv
import datetime as dt
import json
import os
import random

OUT = os.path.dirname(os.path.abspath(__file__))
random.seed(2026)

regions = {
    "Dhaka": ["Gazipur", "Savar", "Narayanganj"],
    "Chattogram": ["Agrabad", "Hathazari"],
    "Rajshahi": ["Bogura", "Natore"],
    "Khulna": ["Jashore", "Satkhira"],
}
products = [  # (category, product, unit, unit price BDT)
    ("Poultry", "Broiler Chicken (live)", "kg", 185),
    ("Poultry", "Layer Eggs", "dozen", 145),
    ("Poultry", "Day-Old Chicks", "piece", 52),
    ("Feed", "Broiler Starter Feed", "bag", 3450),
    ("Feed", "Layer Feed", "bag", 3180),
    ("Dairy", "Fresh Milk", "litre", 90),
    ("Dairy", "Yogurt", "kg", 240),
    ("Processed", "Frozen Chicken Nuggets", "pack", 410),
]
customers = ["Shwapno Retail", "Agora Superstore", "Meena Bazar", "Unimart", "Rahman Traders",
             "Bismillah Poultry Farm", "Green Feed Agency", "Al-Amin Store", "Daily Fresh Ltd", "Hotel Sea Pearl"]
sales_people = ["Tanvir Ahmed", "Nusrat Jahan", "Kamrul Hasan", "Sadia Islam", "Mahbub Alam"]

rows = []
start = dt.date(2026, 1, 1)
for i in range(150):
    region = random.choice(list(regions))
    branch = random.choice(regions[region])
    cat, prod, unit, price = random.choice(products)
    qty = random.randint(5, 60) if cat == "Feed" else random.randint(50, 900)
    date = start + dt.timedelta(days=random.randint(0, 89))
    status = random.choices(["Paid", "Unpaid", "Partial"], [0.65, 0.22, 0.13])[0]
    rows.append({
        "Date": date.isoformat(),
        "Invoice No": f"KF-INV-{2601000 + i}",
        "Region": region,
        "Branch": branch,
        "Category": cat,
        "Product": prod,
        "Customer": random.choice(customers),
        "Qty": qty,
        "Unit": unit,
        "Unit Price": price,
        "Amount": qty * price,
        "Payment Status": status,
        "Salesperson": random.choice(sales_people),
    })
rows.sort(key=lambda r: (r["Date"], r["Invoice No"]))

with open(os.path.join(OUT, "sales_register.csv"), "w", newline="", encoding="utf-8") as f:
    w = csv.DictWriter(f, fieldnames=list(rows[0]))
    w.writeheader()
    w.writerows(rows)


def group(key, value="Amount", where=lambda r: True):
    out = {}
    for r in rows:
        if where(r):
            out[r[key]] = out.get(r[key], 0) + r[value]
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


unpaid = lambda r: r["Payment Status"] == "Unpaid"
truth = {
    "rows": len(rows),
    "total_amount": sum(r["Amount"] for r in rows),
    "total_qty": sum(r["Qty"] for r in rows),
    "by_region": group("Region"),
    "by_category": group("Category"),
    "by_salesperson": group("Salesperson"),
    "unpaid_total": sum(r["Amount"] for r in rows if unpaid(r)),
    "unpaid_by_customer": group("Customer", where=unpaid),
    "status_counts": {s: sum(1 for r in rows if r["Payment Status"] == s) for s in ("Paid", "Unpaid", "Partial")},
    "dhaka_march_invoices": sum(1 for r in rows if r["Region"] == "Dhaka" and r["Date"].startswith("2026-03")),
    "max_invoice": max(rows, key=lambda r: r["Amount"])["Invoice No"],
    "by_month": group("Month", where=lambda r: True) if False else {
        m: sum(r["Amount"] for r in rows if r["Date"][5:7] == m) for m in ("01", "02", "03")},
}
json.dump(truth, open(os.path.join(OUT, "sales_truth.json"), "w"), indent=1)
print(json.dumps({k: truth[k] for k in ("rows", "total_amount", "unpaid_total", "status_counts", "dhaka_march_invoices", "max_invoice")}, indent=1))
print("by_region", truth["by_region"])
