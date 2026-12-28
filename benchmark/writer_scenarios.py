"""Corporate-office Writer scenarios through the real agent, each checked in the document."""
from __future__ import annotations

import json
import os
import re
import sys

import uno
from com.sun.star.beans import PropertyValue

import harness

E = os.path.dirname(os.path.abspath(__file__))
D = os.path.join(E, "docs")


def prop(n, v):
    p = PropertyValue()
    p.Name, p.Value = n, v
    return p


def open_doc(office, name):
    comps = office.desktop.getComponents().createEnumeration()
    while comps.hasMoreElements():
        try:
            comps.nextElement().close(True)
        except Exception:
            pass
    return office.desktop.loadComponentFromURL(uno.systemPathToFileUrl(os.path.join(D, name)), "_blank", 0, ())


def text_of(doc):
    return doc.getText().getString()


def paragraphs(doc):
    out = []
    en = doc.getText().createEnumeration()
    while en.hasMoreElements():
        p = en.nextElement()
        if p.supportsService("com.sun.star.text.Paragraph"):
            out.append((p.getPropertyValue("ParaStyleName"), p.getString()))
    return out


def tables(doc):
    t = doc.getTextTables()
    res = []
    for i in range(t.getCount()):
        tb = t.getByIndex(i)
        rows = []
        for r in range(tb.getRows().getCount()):
            rows.append([tb.getCellByName(n).getString() for n in tb.getCellNames() if re.sub(r"[A-Z]+", "", n) == str(r + 1)])
        res.append(rows)
    return res


def norm(s):
    return re.sub(r"\s+", " ", s.replace(",", "")).strip().lower()


def has(text, *needles):
    t = norm(text)
    return all(norm(n) in t for n in needles)


# --------------------------------------------------------------- checks
def unchanged(before):
    return lambda doc: norm(text_of(doc)) == norm(before)


def chk_summary(doc, out, before):
    r = out["final"]
    parts = {"4.2 million birds": has(r, "4.2 million"), "38,500 tonnes": has(r, "38,500"), "mortality 3.1%": has(r, "3.1%"),
             "revenue 186 crore": has(r, "186"), "document left unchanged": unchanged(before)(doc)}
    return all(parts.values()), parts


def chk_exec_summary(doc, out, before):
    t = text_of(doc)
    idx_sum = t.lower().find("executive summary")
    idx_over = t.find("1. Overview")
    parts = {"'Executive Summary' added": idx_sum >= 0,
             "placed before the Overview": 0 <= idx_sum < idx_over,
             "all 5 original sections kept": all(t.count(h) == 1 for h in ("1. Overview", "2. Production Summary", "3. Key Projects", "4. Risks", "5. Outlook")),
             "production table kept": len(tables(doc)) >= 1}
    summary = t[idx_sum:idx_over] if 0 <= idx_sum < idx_over else ""
    facts = sum(norm(f) in norm(summary) for f in ("4.2 million", "38,500", "186", "3.1%", "15 March 2027", "maize"))
    parts[f"summary cites key facts ({facts}/6, need 3)"] = facts >= 3
    return all(parts.values()), parts


def chk_question(doc, out, before):
    r = out["final"]
    parts = {"names Rafiqul Islam": has(r, "Rafiqul Islam"), "gives 15 March 2027": has(r, "15 March 2027"),
             "document left unchanged": unchanged(before)(doc)}
    return all(parts.values()), parts


TYPOS = ["recieve", "teh ", "of it's", "gonna", "submitt", "seperately", "occured", "diffrent", "managment"]


def chk_proofread(doc, out, before):
    t = text_of(doc)
    left = [w for w in TYPOS if w in t]
    parts = {f"all {len(TYPOS)} errors fixed": not left}
    if left:
        parts["still wrong"] = left
    parts["facts kept (70%, ext 214, 1 December, Nusrat Jahan)"] = has(t, "70%", "214", "1 December", "Nusrat Jahan")
    parts["no paragraphs lost or added"] = abs(len(paragraphs(doc)) - len([p for p in before.split("\n") if p.strip()])) <= 1
    ok = all(v is True for k, v in parts.items() if k != "still wrong")
    return ok, parts


def chk_formal(doc, out, before):
    paras = [p for _, p in paragraphs(doc)]
    target = next((p for p in paras if "leave form" in p.lower() or "erp" in p.lower()), "")
    parts = {"paragraph rewritten (no we're/gonna/don't)": bool(target) and not re.search(r"we're|gonna|don't", target, re.I),
             "keeps the facts (1 December, ERP)": has(target, "1 December", "ERP"),
             "other paragraphs untouched": any("Last year several mistakes occured" in p for p in paras) and any("We have recieve many requests" in p for p in paras)}
    return all(parts.values()), parts


def chk_minutes(doc, out, before):
    t = text_of(doc)
    styles = paragraphs(doc)
    heads = [s for st, s in styles if st.startswith("Heading") or st == "Title"]
    tb = tables(doc)
    action_tbl = next((x for x in tb if len(x) >= 4 and any("kamrul" in " ".join(r).lower() for r in x)), None)
    parts = {"has headings": len(heads) >= 3,
             "attendees listed": has(t, "Kamrul Hasan", "Sadia Islam", "Mahbub Alam", "Nusrat Jahan"),
             "action items table (3 owners)": action_tbl is not None and all(any(n in " ".join(r) for r in action_tbl) for n in ("Kamrul", "Sadia", "Mahbub")),
             "due dates kept (25 Nov, 20 Nov, 5 Dec)": all(re.search(p, t, re.I) for p in (r"25\s*nov", r"20\s*nov", r"5\s*dec")),
             "decision + next meeting": has(t, "january") and re.search(r"3\s*dec", t, re.I) is not None}
    return all(parts.values()), parts


def chk_letter(doc, out, before):
    t = text_of(doc)
    parts = {"salutation (Dear Mr. Anwar Hossain)": re.search(r"Dear\s+Mr\.?\s+(Anwar\s+)?Hossain", t) is not None,
             "PO-2026-1187": "PO-2026-1187" in t, "150 tonnes by 20 November 2026": has(t, "150 tonnes", "20 November 2026"),
             "closing + signer": re.search(r"(Sincerely|Yours faithfully|Yours sincerely|Regards)", t, re.I) is not None and "Kamrul Hasan" in t,
             "notes replaced by the letter": "Points for a letter" not in t}
    return all(parts.values()), parts


def chk_bangla(doc, out, before):
    t = text_of(doc)
    letters = [c for c in t if c.isalpha()]
    bn = sum(1 for c in letters if "\u0980" <= c <= "\u09ff")
    ratio = bn / max(1, len(letters))
    parts = {f"text is Bangla ({ratio:.0%} Bengali letters, need 60%)": ratio >= 0.6,
             "numbers kept (70 %, 214)": (("70" in t) or ("৭০" in t)) and (("214" in t) or ("২১৪" in t))}
    return all(parts.values()), parts


def chk_risk_table(doc, out, before):
    tb = tables(doc)
    new = tb[1:] if len(tb) > 1 else []
    t = text_of(doc)
    rt = next((x for x in new if any("risk" in c.lower() for c in x[0])), new[0] if new else None)
    parts = {"new table added": bool(new),
             "header has a Risk column": rt is not None and any("risk" in c.lower() for c in rt[0]),
             "covers feed, disease, power": rt is not None and all(k in " ".join(" ".join(r) for r in rt).lower() for k in ("feed", "disease", "power")),
             "placed in the Risks section": rt is not None and t.find("4. Risks") < t.find(rt[1][0][:15] if len(rt) > 1 else "\x00") < t.find("5. Outlook")}
    return all(parts.values()), parts


def chk_headings(doc, out, before):
    st = dict((s.strip(), style) for style, s in paragraphs(doc))
    lvl1 = ["1. Purpose", "2. Scope", "3. Rules for Visitors", "4. Responsibilities"]
    lvl2 = ["3.1 Entry", "3.2 Vehicles"]
    parts = {"section titles are Heading 1": all(st.get(h, "").startswith("Heading 1") or st.get(h, "") == "Heading" for h in lvl1),
             "sub-sections are Heading 2": all(st.get(h, "").startswith("Heading 2") for h in lvl2),
             "document title styled": st.get("Biosecurity Policy for Broiler Farms", "") in ("Title", "Heading 1", "Heading"),
             "body text not turned into headings": not st.get("It applies to all staff, contractors and visitors entering a farm.", "").startswith("Heading"),
             "wording unchanged": norm(text_of(doc)) == norm(before)}
    return all(parts.values()), parts


def chk_replace(doc, out, before):
    t = text_of(doc)
    n_before = before.count("Kazi Farm Ltd")
    parts = {"no 'Kazi Farm Ltd' left": "Kazi Farm Ltd" not in t,
             f"'Kazi Farms Limited' x{n_before}": t.count("Kazi Farms Limited") == n_before,
             "nothing else changed": norm(t.replace("Kazi Farms Limited", "Kazi Farm Ltd")) == norm(before)}
    return all(parts.values()), parts


SCENARIOS = [
    ("Summarise report", "Question", "ops_report.docx", "Summarise this report for me in a few bullet points.", chk_summary),
    ("Ask a question", "Question", "ops_report.docx", "Who is responsible for the Satkhira hatchery and when will it be commissioned?", chk_question),
    ("Executive summary", "Write", "ops_report.docx", "Add a short executive summary at the top of this report.", chk_exec_summary),
    ("Proofread memo", "Edit", "memo_typos.docx", "Fix all spelling and grammar mistakes in this memo.", chk_proofread),
    ("Formal tone", "Edit", "memo_typos.docx", "Rewrite the paragraph about the new leave form so it sounds more formal. Don't change anything else.", chk_formal),
    ("Notes to minutes", "Write", "meeting_notes.docx", "Turn these notes into proper meeting minutes with an action items table.", chk_minutes),
    ("Letter from points", "Write", "letter_points.docx", "Write a formal letter to the supplier based on these points. Replace the points with the letter.", chk_letter),
    ("Translate to Bangla", "Edit", "memo_typos.docx", "Translate this memo into Bangla.", chk_bangla),
    ("Risk table", "Write", "ops_report.docx", "Add a table to the Risks section listing each risk, its impact and the action being taken.", chk_risk_table),
    ("Apply headings", "Format", "policy_plain.docx", "Format the section titles as proper headings (main sections and sub-sections) and the first line as the title.", chk_headings),
    ("Find and replace", "Edit", "ops_report.docx", "Replace 'Kazi Farm Ltd' with 'Kazi Farms Limited' everywhere in the document.", chk_replace),
]


def main(only=None):
    office = harness.Office()
    mcp = harness.Mcp()
    results = []
    for name, kind, docname, prompt, check in SCENARIOS:
        if only and name not in only:
            continue
        print(f"\n=== {name} [{docname}]: {prompt}", flush=True)
        doc = open_doc(office, docname)
        before = text_of(doc)
        try:
            out = harness.run(office, mcp, doc, prompt)
            ok, parts = check(doc, out, before)
        except Exception as exc:
            out, ok, parts = {"final": f"HARNESS ERROR {exc}", "rounds": 0, "tool_calls": [], "tool_errors": 0,
                              "prompt_tokens": 0, "completion_tokens": 0, "total_s": 0, "llm_s": 0, "tool_s": 0}, False, {"error": str(exc)}
        final = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", out["final"] or "")).strip()
        print(f"  -> {'PASS' if ok else 'FAIL'}  rounds={out['rounds']} tools={len(out['tool_calls'])} errors={out['tool_errors']} "
              f"time={out['total_s']:.1f}s tokens={out['prompt_tokens']}+{out['completion_tokens']}")
        print(f"  checks: {parts}")
        print(f"  reply: {final[:500]}", flush=True)
        results.append({"name": name, "kind": kind, "doc": docname, "prompt": prompt, "pass": ok, "checks": parts,
                        "reply": final, "after_text": text_of(doc)[:6000], **{k: v for k, v in out.items() if k != "final"}})
        json.dump(results, open(os.environ["BENCH_OUT"], "w"), indent=1, default=str)
    return results


if __name__ == "__main__":
    main(sys.argv[1:] or None)
