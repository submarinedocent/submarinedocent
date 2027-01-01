#!/usr/bin/env python3
"""A link that opens one category names it in the category menu.

    python _test/browser/faq_category_menu.py --browser chromium|firefox|webkit

Starts the site on a temporary disk, never production.  Irving, 1 January
2027:

  1. When a link opens one category (?cat=...), the category menu shows that
     category's name instead of "All categories", for every category.
  2. Choosing "All categories" from that state shows all categories and
     clears ?cat= from the address.  Choosing a different category works as
     before, and Back still behaves: the menu adds no history entries.
  3. An unknown or misspelled ?cat= falls back to "All categories", with no
     errors.
  4. A category with no published answers does not break the page.

Every check runs at 390 and 1440 px.
"""
import argparse
import json
import os
import sys
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from harness import Harness  # noqa: E402

# Created by the test, so the empty case does not depend on what the seed holds.
EMPTY = "Menu Test Empty Category"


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
        h._request("/admin/faq-categories", data=json.dumps({"title": EMPTY}).encode(), method="POST")
        categories = [c["title"] for c in h._request("/api/faq-categories")]
        faqs = h._request("/api/faqs")
        published = [g["category"] for g in faqs if g.get("faqs")]
        check("test baseline: the empty category is listed and has no published answers",
              EMPTY in categories and EMPTY not in published, EMPTY)
        check("test baseline: at least three categories have answers", len(published) >= 3, published)
        first, second = published[0], published[1]

        with sync_playwright() as p:
            engine = getattr(p, args.browser)
            browser = engine.launch(channel=args.channel) if args.channel else engine.launch()
            print(f"{args.browser} {browser.version}")

            for width in (390, 1440):
                print(f"\n  at {width} px")
                page = browser.new_page(viewport={"width": width, "height": 900})
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                base = h.base + "/web/faqs.html"

                def load(query):
                    page.goto(base + query)
                    page.wait_for_function("document.querySelectorAll('#cat-select option').length > 1",
                                           timeout=20000)
                    page.wait_for_timeout(300)

                def menu():
                    return page.evaluate("""() => { const s = document.getElementById('cat-select');
                        return {value: s.value, label: s.options[s.selectedIndex].textContent}; }""")

                def address_cat():
                    return page.evaluate("new URLSearchParams(location.search).get('cat')")

                def shown():
                    return page.evaluate("""() => [...document.querySelectorAll('#content .cat-section')]
                        .map(s => [...s.querySelectorAll('.faq-q-text')].length)""")

                def no_results():
                    return page.is_visible("#no-results")

                def wide():
                    return page.evaluate("document.documentElement.scrollWidth > window.innerWidth")

                print("  1. every category a link opens is named in the menu")
                wrong = []
                for cat in categories:
                    load("?cat=" + urllib.parse.quote(cat))
                    m = menu()
                    if m != {"value": cat, "label": cat}:
                        wrong.append((cat, m))
                check(f"all {len(categories)} categories: the menu shows the category, not All categories",
                      not wrong, wrong)
                load("?cat=" + urllib.parse.quote(first))
                check("the opened category's answers are shown, and only them",
                      len(shown()) == 1 and shown()[0] > 0, shown())
                check("no horizontal scroll", not wide())
                load("?cat=" + first.replace(" ", "+"))
                check("a +-encoded link opens the same category", menu()["value"] == first, menu())

                print("  2. choosing from the menu")
                load("?cat=" + urllib.parse.quote(first))
                page.select_option("#cat-select", second)
                page.wait_for_timeout(400)
                check("another category: the menu names it", menu()["value"] == second, menu())
                check("another category: only its answers are shown", len(shown()) == 1, shown())
                check("another category: the address names it", address_cat() == second, address_cat())
                page.select_option("#cat-select", "all")
                page.wait_for_timeout(400)
                check("All categories: the menu says All categories",
                      menu() == {"value": "all", "label": "All categories"}, menu())
                check("All categories: every category with answers is shown",
                      len(shown()) == len(published), (len(shown()), len(published)))
                check("All categories: ?cat= is gone from the address", address_cat() is None,
                      page.url)
                # The all-categories list has no address of its own: Copy Link
                # gives the plain page there too, which opens the category grid.
                page.reload()
                page.wait_for_selector("#cat-grid .cat-card", timeout=20000)
                check("reloading after All categories opens the FAQ home page, as Copy Link does",
                      page.is_visible("#dashboard") and not page.is_visible("#faq-view"), page.url)
                load("?cat=" + urllib.parse.quote(first))
                page.select_option("#cat-select", second)
                page.wait_for_timeout(400)
                page.reload()
                page.wait_for_function("document.querySelectorAll('#cat-select option').length > 1")
                page.wait_for_timeout(300)
                check("reloading after a menu choice reopens that category",
                      menu()["value"] == second and len(shown()) == 1, menu())

                # Back: home page, then a link to one category, then the menu.
                page.goto(base)
                page.wait_for_selector("#cat-grid .cat-card", timeout=20000)
                load("?cat=" + urllib.parse.quote(first))
                length = page.evaluate("history.length")
                for choice in (second, "all", second):
                    page.select_option("#cat-select", choice)
                    page.wait_for_timeout(300)
                check("the menu added no history entries", page.evaluate("history.length") == length,
                      (length, page.evaluate("history.length")))
                page.go_back()
                page.wait_for_selector("#cat-grid .cat-card", timeout=20000)
                check("Back returns to the page the visitor came from", page.url == base, page.url)
                page.go_forward()
                page.wait_for_function("document.querySelectorAll('#cat-select option').length > 1")
                page.wait_for_timeout(300)
                check("Forward returns to the category as last chosen",
                      menu()["value"] == second and address_cat() == second, (menu(), page.url))

                print("  3. an unknown or misspelled ?cat= falls back to All categories")
                for bad in (first + "x", first.lower(), "No Such Category"):
                    load("?cat=" + urllib.parse.quote(bad))
                    check(f"{bad!r}: the menu says All categories", menu()["value"] == "all", menu())
                    check(f"{bad!r}: every category with answers is shown", len(shown()) == len(published),
                          len(shown()))
                    check(f"{bad!r}: the bad value is removed from the address", address_cat() is None,
                          page.url)
                load("?cat=No+Such+Category&q=torpedo")
                check("other parameters stay in the address", "q=torpedo" in page.url and address_cat() is None,
                      page.url)

                print("  4. a category with no published answers")
                load("?cat=" + urllib.parse.quote(EMPTY))
                check("the menu names the empty category", menu()["value"] == EMPTY, menu())
                check("the page says No results found", no_results(), shown())
                page.select_option("#cat-select", first)
                page.wait_for_timeout(400)
                check("choosing a category from there still works", menu()["value"] == first
                      and len(shown()) == 1 and not no_results(), menu())
                check("no horizontal scroll", not wide())

                check("no page errors", not errors, errors)
                page.close()
            browser.close()
    finally:
        h.stop()
        h.cleanup()

    print(f"\n{args.browser}: {h.checks} checks, {len(h.failures)} failed")
    sys.exit(1 if h.failures or not h.checks else 0)


if __name__ == "__main__":
    main()
