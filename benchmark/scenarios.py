"""Corporate-office Calc scenarios, each with an automatic check of the result."""
from __future__ import annotations

import json
import os
import re
import sys
import time

import harness

E = os.path.dirname(os.path.abspath(__file__))
CSV = os.path.join(E, "sales_register.csv")
T = json.load(open(os.path.join(E, "sales_truth.json")))
N = T["rows"]
LAST = N + 1  # last data row (header is row 1)


def digits(text):
    """Text with thousands separators removed, so 15,179,687 -> 15179687."""
    return re.sub(r"(?<=\d),(?=\d{3})", "", text or "")


def has_num(text, value):
    return re.search(rf"(?<![\d.]){value}(?![\d])", digits(text)) is not None


def sheet(doc):
    return doc.Sheets.getByIndex(0)


def cell(sh, a1):
    return sh.getCellRangeByName(a1)


def find_row_with(sh, col, text, rows=range(1, LAST + 6)):
    for r in rows:
        if text.lower() in cell(sh, f"{col}{r}").getString().lower():
            return r
    return None


def col_values(sh, col, r0, r1):
    return [cell(sh, f"{col}{r}").getValue() for r in range(r0, r1 + 1)]


# ---------------------------------------------------------------- checks
def chk_summary(doc, out):
    t = out["final"]
    parts = {
        "total revenue 15,179,687": has_num(t, T["total_amount"]),
        "150 invoices": has_num(t, 150),
        "top region Rajshahi": "rajshahi" in t.lower(),
        "unpaid count 26": has_num(t, 26),
    }
    return all(parts.values()), parts


def chk_outstanding(doc, out):
    t = out["final"]
    top_cust, top_amt = next(iter(T["unpaid_by_customer"].items()))
    parts = {f"unpaid total {T['unpaid_total']:,}": has_num(t, T["unpaid_total"]),
             f"top debtor {top_cust}": top_cust.lower() in t.lower(),
             f"its amount {top_amt:,}": has_num(t, top_amt)}
    return all(parts.values()), parts


def chk_dhaka_march(doc, out):
    parts = {f"answer {T['dhaka_march_invoices']}": has_num(out["final"], T["dhaka_march_invoices"])}
    return all(parts.values()), parts


def chk_monthly(doc, out):
    t = out["final"]
    parts = {f"month {m}: {v:,}": has_num(t, v) for m, v in T["by_month"].items()}
    return all(parts.values()), parts


def chk_vat(doc, out):
    sh = sheet(doc)
    vat_col = tot_col = None
    for c in "NOPQ":
        h = cell(sh, f"{c}1").getString().lower()
        if "vat" in h and "total" not in h and vat_col is None:
            vat_col = c
        elif "total" in h or "incl" in h:
            tot_col = c
    parts = {"VAT header": vat_col is not None, "Total incl. VAT header": tot_col is not None}
    if vat_col and tot_col:
        bad = [r for r in range(2, LAST + 1)
               if abs(cell(sh, f"{vat_col}{r}").getValue() - 0.15 * cell(sh, f"K{r}").getValue()) > 0.01
               or abs(cell(sh, f"{tot_col}{r}").getValue() - 1.15 * cell(sh, f"K{r}").getValue()) > 0.01]
        parts[f"all {N} rows correct"] = not bad
        if bad:
            parts["first bad row"] = bad[0]
        parts["uses formulas"] = cell(sh, f"{vat_col}2").getFormula().startswith("=")
    ok = all(v is True for k, v in parts.items() if k != "first bad row")
    return ok, parts


def chk_total_row(doc, out):
    sh = sheet(doc)
    r = None
    for rr in range(LAST + 1, LAST + 5):
        if abs(cell(sh, f"K{rr}").getValue() - T["total_amount"]) < 0.5:
            r = rr
    parts = {"Amount total 15,179,687 below data": r is not None}
    if r:
        parts[f"Qty total {T['total_qty']:,}"] = abs(cell(sh, f"H{r}").getValue() - T["total_qty"]) < 0.5
        parts["is a SUM formula"] = "SUM" in cell(sh, f"K{r}").getFormula().upper()
        parts["has a label"] = any("total" in cell(sh, f"{c}{r}").getString().lower() for c in "ABCDEFG")
    return all(parts.values()), parts


def chk_region_sheet(doc, out):
    names = list(doc.Sheets.getElementNames())
    target = next((n for n in names if "region" in n.lower()), None)
    parts = {"new sheet 'Region Summary'": target is not None}
    if target:
        sh = doc.Sheets.getByName(target)
        found = {}
        for r in range(1, 15):
            for c in "ABCDEF":
                name = cell(sh, f"{c}{r}").getString()
                if name in T["by_region"]:
                    nxt = chr(ord(c) + 1)
                    found[name] = cell(sh, f"{nxt}{r}").getValue()
        for reg, val in T["by_region"].items():
            parts[f"{reg} {val:,}"] = abs(found.get(reg, -1) - val) < 0.5
    return all(parts.values()), parts


def chk_sort(doc, out):
    sh = sheet(doc)
    amounts = col_values(sh, "K", 2, LAST)
    integrity = all(abs(cell(sh, f"H{r}").getValue() * cell(sh, f"J{r}").getValue() - cell(sh, f"K{r}").getValue()) < 0.5
                    for r in range(2, LAST + 1))
    parts = {"header still in row 1": cell(sh, "K1").getString() == "Amount",
             "descending by Amount": all(a >= b for a, b in zip(amounts, amounts[1:])),
             f"largest invoice {T['max_invoice']} on row 2": cell(sh, "B2").getString() == T["max_invoice"],
             "rows kept intact (Qty x Price = Amount)": integrity,
             f"still {N} rows": cell(sh, f"B{LAST}").getString().startswith("KF-INV") and not cell(sh, f"B{LAST + 1}").getString()}
    return all(parts.values()), parts


def chk_highlight(doc, out):
    sh = sheet(doc)
    cf_count = 0
    try:
        cf_count = sh.ConditionalFormats.getLength()
    except Exception:
        pass
    unpaid_rows = [r for r in range(2, LAST + 1) if cell(sh, f"L{r}").getString() == "Unpaid"]
    other_rows = [r for r in range(2, LAST + 1) if cell(sh, f"L{r}").getString() != "Unpaid"]
    colored = lambda r: any(cell(sh, f"{c}{r}").CellBackColor not in (-1, 0xFFFFFF) for c in "ABKL")
    if cf_count:
        parts = {"conditional format rule added": True}
        return True, parts
    parts = {f"all {len(unpaid_rows)} unpaid rows highlighted": all(colored(r) for r in unpaid_rows),
             "no paid/partial rows highlighted": not any(colored(r) for r in other_rows)}
    return all(parts.values()), parts


def chk_format(doc, out):
    sh = sheet(doc)
    a1 = cell(sh, "A1")
    fmt = doc.NumberFormats.getByKey(cell(sh, "K2").NumberFormat).FormatString
    frozen = False
    try:
        frozen = doc.getCurrentController().hasFrozenPanes()
    except Exception:
        pass
    parts = {"header bold": a1.CharWeight >= 150,
             "header background set": a1.CellBackColor not in (-1, 0xFFFFFF),
             "header text white": (a1.CharColor & 0xFFFFFF) == 0xFFFFFF,
             f"Amount thousands separator ({fmt})": "#,##" in fmt or "#.##" in fmt,
             "header row frozen": frozen}
    return all(parts.values()), parts


def chk_chart(doc, out):
    total = sum(doc.Sheets.getByName(n).getCharts().getCount() for n in doc.Sheets.getElementNames())
    parts = {"chart inserted": total >= 1}
    return all(parts.values()), parts


SCENARIOS = [
    ("Management summary", "Analysis", "Give me a short summary of this sales register for management.", chk_summary),
    ("Outstanding dues", "Analysis", "What is the total outstanding amount from Unpaid invoices, and which customer owes us the most?", chk_outstanding),
    ("Filtered count", "Analysis", "How many invoices did the Dhaka region have in March 2026?", chk_dhaka_march),
    ("Monthly revenue", "Analysis", "What was the total revenue in each month (January, February, March)?", chk_monthly),
    ("VAT columns", "Formulas", "Add a VAT column (15% of Amount) and a 'Total incl. VAT' column for every invoice.", chk_vat),
    ("Totals row", "Formulas", "Add a total row below the data that sums Qty and Amount.", chk_total_row),
    ("Region summary sheet", "Report", "Create a new sheet called 'Region Summary' with total revenue for each region.", chk_region_sheet),
    ("Sort", "Data", "Sort the data by Amount, highest first.", chk_sort),
    ("Highlight unpaid", "Formatting", "Highlight all Unpaid invoices in light red.", chk_highlight),
    ("Professional formatting", "Formatting", "Make the header row bold with a dark blue background and white text, format Amount and Unit Price with thousands separators, and freeze the header row.", chk_format),
    ("Chart", "Report", "Insert a bar chart showing total revenue by region.", chk_chart),
]


def main(only=None):
    office = harness.Office()
    mcp = harness.Mcp()
    results = []
    for name, kind, prompt, check in SCENARIOS:
        if only and name not in only:
            continue
        print(f"\n=== {name}: {prompt}", flush=True)
        doc = office.open_csv(CSV)
        try:
            out = harness.run(office, mcp, doc, prompt)
            ok, parts = check(doc, out)
        except Exception as exc:
            out, ok, parts = {"final": f"HARNESS ERROR {exc}", "rounds": 0, "tool_calls": [], "tool_errors": 0,
                              "prompt_tokens": 0, "completion_tokens": 0, "total_s": 0, "llm_s": 0, "tool_s": 0}, False, {"error": str(exc)}
        final = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", out["final"] or "")).strip()
        print(f"  -> {'PASS' if ok else 'FAIL'}  rounds={out['rounds']} tools={len(out['tool_calls'])} errors={out['tool_errors']} "
              f"time={out['total_s']:.1f}s tokens={out['prompt_tokens']}+{out['completion_tokens']}")
        print(f"  checks: {parts}")
        print(f"  reply: {final[:600]}", flush=True)
        results.append({"name": name, "kind": kind, "prompt": prompt, "pass": ok, "checks": parts,
                        "reply": final, **{k: v for k, v in out.items() if k != "final"}})
        json.dump(results, open(os.environ["BENCH_OUT"], "w"), indent=1, default=str)
    return results


if __name__ == "__main__":
    main(sys.argv[1:] or None)
