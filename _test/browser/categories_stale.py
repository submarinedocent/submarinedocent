#!/usr/bin/env python3
"""The Categories editor never saves over an answer changed elsewhere.

    python _test/browser/categories_stale.py --browser chromium|firefox|webkit

Starts the site on a temporary disk, never production.  A save from the
Categories editor writes the question and answer from the copy the page
loaded; an edit made since in the FAQ editor, another tab or by another
editor would have been overwritten without a word (Irving, 24 December
2026).

  1. The answer changed on the server after the page loaded: Save refuses
     with "This answer was changed elsewhere. Reload it before saving.",
     writes nothing (the category name included), and keeps the edit open.
  2. The same for a question changed elsewhere, and for "Save, then
     continue" in the leave dialog, which stays on the FAQ.
  3. A record deleted elsewhere is refused the same way.
  4. After reloading the page the edit saves; saving the same FAQ twice
     from one page load saves both times (the page's own save is not
     mistaken for someone else's).
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from harness import PASSWORD, USER, Harness  # noqa: E402

STALE = "This answer was changed elsewhere. Reload it before saving."
MINE = " ZZMINE"
THEIRS = " ZZELSEWHERE"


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
        def server(cid):
            return h._request(f"/admin/faq/{cid}")

        def change_elsewhere(cid, **fields):
            rec = server(cid)
            body = {"title": fields.get("title", rec["title"]), "text": fields.get("text", rec["text"])}
            h._request(f"/admin/faq/{cid}", data=json.dumps(body).encode(), method="PUT")

        def categories():
            return [c["title"] for c in h._request("/api/faq-categories")]

        with sync_playwright() as p:
            engine = getattr(p, args.browser)
            browser = engine.launch(channel=args.channel) if args.channel else engine.launch()
            print(f"{args.browser} {browser.version}")
            ctx = browser.new_context(http_credentials={"username": USER, "password": PASSWORD},
                                      viewport={"width": 1440, "height": 1000})
            errors, dialogs = [], []
            page = None

            def new_page():
                nonlocal page
                if page:
                    page.close()
                page = ctx.new_page()
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.on("dialog", lambda d: (dialogs.append(d.type), d.dismiss()))
                page.goto(h.base + "/web/edit_categories.html")
                page.wait_for_selector(".edit-btn[data-title]", timeout=30000)

            new_page()
            titles = page.eval_on_selector_all(".edit-btn[data-title]", "es => es.map(e => e.dataset.title)")
            category = next((t for t in titles if page.evaluate("t => faqsForCategory(t).length", t) >= 4), None)
            check("a category with four FAQs exists in the seed", bool(category), titles)

            def open_panel():
                page.click(f'.edit-btn[data-title="{category}"]')
                page.wait_for_selector("#edit-category-backdrop.open .faq-edit-open")

            def open_faq(cid):
                page.click(f'.faq-edit-open[data-id="{cid}"]')
                page.wait_for_selector(f'.edit-faq-editor[data-id="{cid}"] .faq-edit-area')

            def type_answer(text):
                page.locator(".faq-edit-area").click()
                page.keyboard.press("ControlOrMeta+End")
                page.keyboard.type(text)
                page.wait_for_function("!!document.querySelector('#edit-category-faqs .unsaved-pill:not([hidden])')",
                                       timeout=3000)

            def save():
                page.click("#edit-category-name-save")
                page.wait_for_function(
                    "() => { const t = document.getElementById('edit-category-name-status').textContent;"
                    " return t && t !== 'Saving\u2026'; }", timeout=15000)
                return page.inner_text("#edit-category-name-status").strip()

            def state():
                return page.evaluate("""() => ({
                    open: document.querySelector('.edit-faq-editor')?.dataset.id || null,
                    answer: document.querySelector('.faq-edit-area')?.innerText || '',
                    pill: !!document.querySelector('#edit-category-faqs .unsaved-pill:not([hidden])'),
                })""")

            open_panel()
            a, b, c, d = page.eval_on_selector_all(".faq-edit-open", "es => es.slice(0, 4).map(e => e.dataset.id)")

            print("  1. the answer changed elsewhere")
            open_faq(a)
            type_answer(MINE)
            change_elsewhere(a, text=server(a)["text"] + f"<p>{THEIRS.strip()}</p>")
            page.fill("#edit-category-name", category + " renamed")
            msg = save()
            check("Save refuses with the message", msg == STALE, msg)
            check("the other change is kept on the server, and mine was not written",
                  THEIRS.strip() in server(a)["text"] and MINE.strip() not in server(a)["text"])
            check("the category was not renamed either",
                  category in categories() and category + " renamed" not in categories())
            s = state()
            check("the FAQ stays open with my edit and its marker",
                  s["open"] == a and MINE.strip() in s["answer"] and s["pill"], s)
            check("no browser dialog", not dialogs, dialogs)

            print("  2. the question changed elsewhere; Save, then continue")
            new_page()
            open_panel()
            open_faq(b)
            type_answer(MINE)
            change_elsewhere(b, title=server(b)["title"] + THEIRS)
            page.click(f'.faq-edit-open[data-id="{c}"]')
            page.wait_for_function("document.getElementById('leave-backdrop').classList.contains('open')",
                                   timeout=5000)
            page.click("#leave-save")
            page.wait_for_function(
                f"document.getElementById('edit-category-name-status').textContent === {json.dumps(STALE)}",
                timeout=15000)
            s = state()
            check("Save, then continue refuses and stays on the FAQ with my edit",
                  s["open"] == b and MINE.strip() in s["answer"], s)
            check("the question changed elsewhere is kept, and my answer was not written",
                  server(b)["title"].endswith(THEIRS) and MINE.strip() not in server(b)["text"])

            print("  3. deleted elsewhere")
            new_page()
            open_panel()
            open_faq(d)
            type_answer(MINE)
            h._request(f"/admin/faq/{d}", method="DELETE")
            msg = save()
            check("a FAQ deleted elsewhere is refused with the message", msg == STALE, msg)

            print("  4. after a reload it saves; two saves from one load")
            new_page()
            open_panel()
            open_faq(a)
            type_answer(MINE)
            msg = save()
            check("after reloading, the edit saves", msg == "Saved." and MINE.strip() in server(a)["text"], msg)
            open_faq(a)
            type_answer(" ZZAGAIN")
            msg = save()
            check("a second save of the same FAQ from the same page load saves",
                  msg == "Saved." and "ZZAGAIN" in server(a)["text"], msg)
            open_faq(c)
            type_answer(MINE)
            msg = save()
            check("an unchanged FAQ saves as before", msg == "Saved." and MINE.strip() in server(c)["text"], msg)

            check("no browser dialog at any point", not dialogs, dialogs)
            check("no script errors on the page", not errors, errors)
            browser.close()
    finally:
        h.stop()
        h.cleanup()
    print(f"\n{args.browser}: {h.checks} checks, {len(h.failures)} failed")
    sys.exit(1 if h.failures or not h.checks else 0)


if __name__ == "__main__":
    main()
