#!/usr/bin/env python3
"""The Categories editor does not let an unsaved FAQ edit go without asking.

    python _test/browser/categories_unsaved.py --browser chromium|firefox|webkit

Starts the site on a temporary disk, never production.  On 23 December 2026
an editor found that clicking Edit on another FAQ in a category's panel
dropped the open FAQ's unsaved edit without a word; so did Delete on
another FAQ, closing the panel (x, Escape, a click outside) and closing the
tab.

  1. An answer-only edit marks the open FAQ and puts a dot in the tab title.
  2. Edit on another FAQ asks with the page's own dialog, never confirm().
     Keep editing, Escape and a click outside it each stay, edit intact.
  3. Discard my changes opens the other FAQ; the server never had the edit.
  4. Save, then continue writes the edit and opens the other FAQ.
  5. The x, Escape and a click outside the panel ask; so does Delete on
     another FAQ.  A toolbar change and a category rename count as changes.
  6. A clean panel opens another FAQ and closes without asking.
  7. Closing the tab with an unsaved edit gets the browser's leave warning.
"""
import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from harness import PASSWORD, USER, Harness  # noqa: E402

MARK = " ZZUNSAVED"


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
        with sync_playwright() as p:
            engine = getattr(p, args.browser)
            browser = engine.launch(channel=args.channel) if args.channel else engine.launch()
            print(f"{args.browser} {browser.version}")
            ctx = browser.new_context(http_credentials={"username": USER, "password": PASSWORD},
                                      viewport={"width": 1440, "height": 1000})
            errors, dialogs = [], []

            def new_page():
                page = ctx.new_page()
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.on("dialog", lambda d: (dialogs.append(d.type), d.dismiss()))
                page.goto(h.base + "/web/edit_categories.html")
                page.wait_for_selector(".edit-btn[data-title]", timeout=30000)
                return page

            page = new_page()
            # A category with at least three FAQs.
            titles = page.eval_on_selector_all(".edit-btn[data-title]", "es => es.map(e => e.dataset.title)")
            category = None
            for t in titles:
                n = page.evaluate("t => faqsForCategory(t).length", t)
                if n >= 3:
                    category = t
                    break
            check("a category with three FAQs exists in the seed", bool(category), titles)

            def open_panel():
                page.click(f'.edit-btn[data-title="{category}"]')
                page.wait_for_selector("#edit-category-backdrop.open .faq-edit-open")

            def leave_open():
                return page.evaluate("document.getElementById('leave-backdrop').classList.contains('open')")

            def wait_leave():
                page.wait_for_function("document.getElementById('leave-backdrop').classList.contains('open')",
                                       timeout=5000)

            def open_faq(cid):
                page.click(f'.faq-edit-open[data-id="{cid}"]')
                page.wait_for_selector(f'.edit-faq-editor[data-id="{cid}"] .faq-edit-area')

            def type_answer(text):
                page.locator(".faq-edit-area").click()
                page.keyboard.press("ControlOrMeta+End")
                page.keyboard.type(text)
                # The marker is redrawn on the next tick; the dialog checks the text itself.
                page.wait_for_function("!!document.querySelector('#edit-category-faqs .unsaved-pill:not([hidden])')",
                                       timeout=3000)

            def state():
                return page.evaluate("""() => ({
                    open: document.querySelector('.edit-faq-editor')?.dataset.id || null,
                    answer: document.querySelector('.faq-edit-area')?.innerText || '',
                    pill: !!document.querySelector('#edit-category-faqs .unsaved-pill:not([hidden])'),
                    tab: document.title.startsWith('\\u2022 '),
                    panel: document.getElementById('edit-category-backdrop').classList.contains('open'),
                    leave: document.getElementById('leave-backdrop').classList.contains('open'),
                })""")

            def server_text(cid):
                return h._request(f"/admin/faq/{cid}")["text"]

            open_panel()
            a, b, c = page.eval_on_selector_all(".faq-edit-open", "es => es.slice(0, 3).map(e => e.dataset.id)")

            print("  1. the marker")
            open_faq(a)
            s = state()
            check("a clean FAQ shows no marker", not s["pill"] and not s["tab"], s)
            type_answer(MARK)
            s = state()
            check("an answer-only edit shows the pill and the tab dot", s["pill"] and s["tab"], s)

            print("  2. Edit on another FAQ: keep editing, Escape, a click outside")
            page.click(f'.faq-edit-open[data-id="{b}"]')
            wait_leave()
            check("the page's own dialog asks, and confirm() is not used", not dialogs, dialogs)
            check("the dialog names the FAQ", "You have changed" in page.inner_text("#leave-text"))
            check("Keep editing has the focus",
                  page.evaluate("document.activeElement && document.activeElement.id") == "leave-stay")
            page.click("#leave-stay")
            s = state()
            check("Keep editing stays on the FAQ, edit intact", s["open"] == a and MARK.strip() in s["answer"]
                  and not s["leave"], s)
            page.click(f'.faq-edit-open[data-id="{b}"]')
            wait_leave()
            page.keyboard.press("Escape")
            s = state()
            check("Escape on the dialog stays, and leaves the panel open",
                  s["open"] == a and MARK.strip() in s["answer"] and s["panel"] and not s["leave"], s)
            page.click(f'.faq-edit-open[data-id="{b}"]')
            wait_leave()
            page.mouse.click(10, 500)
            s = state()
            check("a click outside the dialog stays", s["open"] == a and not s["leave"], s)

            print("  3. discard")
            before_a = server_text(a)
            page.click(f'.faq-edit-open[data-id="{b}"]')
            wait_leave()
            page.click("#leave-discard")
            page.wait_for_selector(f'.edit-faq-editor[data-id="{b}"]')
            s = state()
            check("Discard opens the other FAQ, with no marker", s["open"] == b and not s["pill"] and not s["tab"], s)
            check("the server never had the discarded edit",
                  server_text(a) == before_a and MARK.strip() not in server_text(a))

            print("  4. save, then continue")
            type_answer(MARK)
            page.click(f'.faq-edit-open[data-id="{c}"]')
            wait_leave()
            page.click("#leave-save")
            page.wait_for_selector(f'.edit-faq-editor[data-id="{c}"]', timeout=15000)
            s = state()
            check("Save, then continue opens the other FAQ, with no marker",
                  s["open"] == c and not s["pill"] and not s["tab"], s)
            check("the server has the saved edit", MARK.strip() in server_text(b), server_text(b)[:200])

            print("  5. closing the panel, Delete, the toolbar, a rename")
            type_answer(MARK)
            page.click("#edit-category-close")
            wait_leave()
            page.click("#leave-stay")
            check("the x asks, and Keep editing keeps the panel", state()["panel"] and state()["open"] == c)
            page.keyboard.press("Escape")
            wait_leave()
            page.click("#leave-stay")
            check("Escape on the panel asks", state()["panel"] and state()["open"] == c)
            page.mouse.click(5, 500)
            if not leave_open():
                page.wait_for_timeout(300)
            check("a click outside the panel asks", leave_open() or not state()["panel"], state())
            if leave_open():
                page.click("#leave-stay")
            page.click(f'.faq-delete[data-id="{a}"]')
            wait_leave()
            page.click("#leave-stay")
            check("Delete on another FAQ asks first, and nothing is deleted",
                  state()["open"] == c and page.locator(f'.faq-edit-open[data-id="{a}"]').count() == 1 and not dialogs,
                  dialogs)
            page.click(f'.faq-edit-open[data-id="{a}"]')
            wait_leave()
            page.click("#leave-discard")
            page.wait_for_selector(f'.edit-faq-editor[data-id="{a}"]')
            page.locator(".faq-edit-area").click()
            page.keyboard.press("ControlOrMeta+a")
            page.locator(".edit-faq-editor .rich-host button").first.click()
            page.wait_for_timeout(200)
            check("a toolbar change alone counts as unsaved", state()["pill"], state())
            page.click(f'.faq-edit-open[data-id="{b}"]')
            wait_leave()
            page.click("#leave-discard")
            page.wait_for_selector(f'.edit-faq-editor[data-id="{b}"]')
            page.fill("#edit-category-name", category + " renamed")
            page.click("#edit-category-close")
            wait_leave()
            page.click("#leave-discard")
            page.wait_for_timeout(300)
            check("an unsaved rename asks before the panel closes, and Discard closes it",
                  not state()["panel"] and not state()["tab"], state())

            print("  6. a clean panel moves and closes without asking")
            open_panel()
            open_faq(a)
            open_faq(b)
            check("Edit between clean FAQs does not ask", not leave_open() and state()["open"] == b)
            page.click("#edit-category-close")
            page.wait_for_timeout(300)
            check("a clean panel closes without asking", not leave_open() and not state()["panel"])

            print("  7. closing the tab")
            spare = ctx.new_page()
            open_panel()
            open_faq(a)
            type_answer(MARK)
            dialogs.clear()
            page.close(run_before_unload=True)
            spare.wait_for_timeout(800)   # Playwright delivers the dialog event only during a call
            check("an unsaved edit gets the browser's leave warning", "beforeunload" in dialogs, dialogs)
            page = new_page()
            open_panel()
            open_faq(a)
            dialogs.clear()
            page.close(run_before_unload=True)
            spare.wait_for_timeout(800)
            check("a clean panel closes the tab without a warning", not dialogs, dialogs)

            check("no script errors on the page", not errors, errors)
            browser.close()
    finally:
        h.stop()
        h.cleanup()
    print(f"\n{args.browser}: {h.checks} checks, {len(h.failures)} failed")
    sys.exit(1 if h.failures or not h.checks else 0)


if __name__ == "__main__":
    main()
