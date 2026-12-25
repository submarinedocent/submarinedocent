#!/usr/bin/env python3
"""A boat's history category shows its headings; glossary hovers match
curly apostrophes and plurals.

    python _test/browser/faq_category_headings_glossary.py --browser chromium|firefox|webkit

Starts the site on a temporary disk, never production.  Irving, 24 December
2026:

  1. The FAQ page filtered to a category whose records are all one boat's
     (USS Pampanito History) groups them under that boat's headings, in the
     same order and with the same records as the boat view (?boat=SS-383),
     whether the category comes from the URL or the category menu.
  2. A category that mixes boats or has untagged records (Hull and
     Compartments), and a one-boat category with no headings (USS Cod
     History), keep the plain list.
  3. "pharmacist’s mate" (curly apostrophe) hovers as the glossary term
     "Pharmacist's mate"; "pharmacist mates" hovers as "Pharmacist mate";
     the tooltip shows the definition.  "sinks" (washbasins) is not the
     glossary's Sink.
"""
import argparse
import json
import os
import sys
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
from harness import Harness  # noqa: E402

PAMPANITO = "USS Pampanito History"


def heading_order(hull):
    with open(os.path.join(ROOT, "corpora", "boats.jsonl"), encoding="utf-8") as f:
        for line in f:
            if line.strip():
                b = json.loads(line)
                if b.get("hull") == hull:
                    return b.get("heading_order") or []
    return []


def category_size(category):
    with open(os.path.join(ROOT, "corpora", "dieselsubs_faq_corpus.jsonl"), encoding="utf-8") as f:
        return sum(1 for line in f if line.strip() and json.loads(line).get("category") == category
                   and not json.loads(line).get("draft"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--browser", required=True, choices=["chromium", "firefox", "webkit"])
    ap.add_argument("--channel", default=None, help="e.g. chrome, to use an installed Chrome")
    args = ap.parse_args()
    sys.stdout.reconfigure(errors="replace")

    from playwright.sync_api import sync_playwright

    h = Harness()
    h.start()
    check = h.check
    try:
        # The seed glossary has "Pharmacist mate" only; production also has
        # "Pharmacist's mate", typed with the straight apostrophe.
        h._request("/admin/glossary", data=json.dumps({
            "term": "Pharmacist's mate",
            "definition": "a Navy medic during WW2.",
        }).encode(), method="POST")

        with sync_playwright() as p:
            engine = getattr(p, args.browser)
            browser = engine.launch(channel=args.channel) if args.channel else engine.launch()
            print(f"{args.browser} {browser.version}")
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))

            def load(query):
                page.goto(h.base + "/web/faqs.html?" + query)
                page.wait_for_selector("#content .cat-section .faq-item", state="attached", timeout=20000)
                page.wait_for_timeout(300)

            def sections():
                return page.evaluate("""() => [...document.querySelectorAll('#content .cat-section')]
                    .map(s => ({h: (s.querySelector('h2') || {}).textContent || '',
                                q: [...s.querySelectorAll('.faq-q-text')].map(e => e.textContent)}))""")

            print("  1. a boat's history category shows the boat's headings")
            load("boat=SS-383")
            boat_view = sections()
            expected = heading_order("SS-383") + ["Other questions"]
            check("the boat view shows the heading order (test baseline)",
                  [s["h"] for s in boat_view] == expected, [s["h"] for s in boat_view])
            load("cat=" + urllib.parse.quote(PAMPANITO))
            cat_view = sections()
            check("the category view shows the same headings in the same order",
                  [s["h"] for s in cat_view] == expected, [s["h"] for s in cat_view])
            # The boat view also lists the boat's records filed in other
            # categories; leaving those out, each heading must hold the same
            # records in the same order.
            in_cat = {q for s in cat_view for q in s["q"]}
            check("each heading holds the same records, in the same order, as the boat view",
                  [s["q"] for s in cat_view] == [[q for q in s["q"] if q in in_cat] for s in boat_view],
                  [s["q"][:2] for s in cat_view])
            check("every record in the category is shown", len(in_cat) == category_size(PAMPANITO), len(in_cat))
            load("cat=" + urllib.parse.quote("Hull and Compartments"))
            page.select_option("#cat-select", PAMPANITO)
            page.wait_for_timeout(500)
            check("choosing the category from the menu groups it the same way",
                  [s["h"] for s in sections()] == expected, [s["h"] for s in sections()])

            print("  2. other categories keep the plain list")
            for cat in ("Hull and Compartments", "USS Cod History"):
                load("cat=" + urllib.parse.quote(cat))
                s = sections()
                check(f"{cat}: one section, no heading", len(s) == 1 and not s[0]["h"].strip(),
                      [x["h"] for x in s])
            page.select_option("#cat-select", "all")
            page.wait_for_timeout(500)
            heads = [x["h"] for x in sections()]
            check("All categories still shows category names, not boat headings",
                  PAMPANITO in heads and "After the war" not in heads, heads[:20])

            print("  3. glossary hover")

            def spans_in(category):
                # Not a search: a search marks the matched word, which splits
                # the phrase in two (as it does on main).
                load("cat=" + urllib.parse.quote(category))
                page.wait_for_function("document.querySelectorAll('.subdoc-glossary-term').length > 0",
                                       timeout=15000)
                return page.evaluate("""() => [...document.querySelectorAll('.subdoc-glossary-term')]
                    .map(s => [s.textContent, s.dataset.glossaryTerm])""")

            def pharm(spans):
                return [x for x in spans if "harmac" in x[0]]

            crews = spans_in("Crews Aboard U. S. Subs in WW2")
            check("\u201cpharmacist mates\u201d hovers as Pharmacist mate",
                  ["pharmacist mates", "Pharmacist mate"] in crews, pharm(crews))
            hull = spans_in("Hull and Compartments")
            check("the straight singular \u201cPharmacist mate\u201d still hovers",
                  ["Pharmacist mate", "Pharmacist mate"] in hull, pharm(hull))
            check("\u201csinks\u201d (washbasins) is not the glossary's Sink",
                  not [x for x in hull if x[0].lower() == "sinks"], [x for x in hull if "ink" in x[0]])
            attacks = spans_in("Attacks and Battles, Small and Large")
            check("the straight apostrophe \u201cPharmacist's Mate\u201d still hovers",
                  ["Pharmacist's Mate", "Pharmacist's mate"] in attacks, pharm(attacks))
            pamp = spans_in(PAMPANITO)
            check("a curly-apostrophe \u201cpharmacist\u2019s mate\u201d hovers as Pharmacist's mate",
                  ["pharmacist\u2019s mate", "Pharmacist's mate"] in pamp, pharm(pamp))
            item = page.locator(".faq-item", has_text="Where did they put them all?").first
            item.locator(".faq-q").click()
            target = item.locator(".subdoc-glossary-term", has_text="pharmacist\u2019s mate").first
            target.scroll_into_view_if_needed()
            target.hover()
            page.wait_for_selector(".subdoc-glossary-tooltip.is-visible", timeout=5000)
            tip = page.inner_text(".subdoc-glossary-tooltip.is-visible")
            check("its tooltip shows the definition", "Navy medic" in tip, tip)

            check("no page errors", not errors, errors)
            browser.close()
    finally:
        h.stop()
        h.cleanup()

    print(f"\n{args.browser}: {h.checks} checks, {len(h.failures)} failed")
    sys.exit(1 if h.failures or not h.checks else 0)


if __name__ == "__main__":
    main()
