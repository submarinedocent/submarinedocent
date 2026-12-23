#!/usr/bin/env python3
"""The FAQ editor does not let unsaved changes go without asking.

    python _test/browser/faq_editor_unsaved.py --browser chromium|firefox|webkit

Starts the site on a temporary disk, never production.  On 22 December 2026
an editor lost edits by opening the next record before saving.  The editor
asked with the browser's confirm(), "Discard them?", where OK, the button
people press to move on, discarded; and the only "Unsaved changes" line sat
by Save, below the fold on a long answer.

  1. An edit marks the record: a pill beside its ID, its row in the list,
     and a dot in the tab title.  A clean record shows none of them.
  2. Opening another record with unsaved changes shows the page's own
     dialog, never confirm().  Keep editing, Escape and a click outside it
     each stay, with the edit still in the form.
  3. Discard my changes opens the other record; the server never had the edit.
  4. Save, then continue writes the edit and opens the other record.
  5. Save, then continue with a save that cannot happen (no title) stays,
     with the edit still there.
  6. New FAQ and a Trash item ask the same way.
  7. A clean record opens the next without asking.
  8. Closing the tab with unsaved changes gets the browser's leave warning,
     and a saved record does not.
"""
import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from harness import PASSWORD, USER, Harness  # noqa: E402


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
                page.goto(h.base + "/web/faq_editor.html")
                page.wait_for_selector(".entry-item", timeout=30000)
                return page

            page = new_page()
            ids = page.eval_on_selector_all(".entry-item", "es => es.slice(0, 3).map(e => e.dataset.id)")
            a, b, c = ids

            def open_record(cid):
                page.locator(f'.entry-item[data-id="{cid}"]').click()
                page.wait_for_function(f"document.getElementById('edit-chunk-id')?.textContent === '{cid}'",
                                       timeout=10000)

            def shown():
                return page.evaluate("""() => ({
                    id: document.getElementById('edit-chunk-id')?.textContent,
                    title: document.getElementById('edit-title')?.value,
                    pill: !document.getElementById('unsaved-pill')?.hidden,
                    row: !!document.querySelector('.entry-item.selected.unsaved'),
                    tab: document.title.startsWith('\\u2022 '),
                    dialog: document.getElementById('leave-backdrop').classList.contains('open'),
                })""")

            def type_at_end(text):
                page.click("#edit-title")
                page.keyboard.press("End")
                page.keyboard.type(text)

            def try_open(cid):
                page.locator(f'.entry-item[data-id="{cid}"]').click()
                page.wait_for_function("document.getElementById('leave-backdrop').classList.contains('open')",
                                       timeout=5000)

            def title_on_server(cid):
                return h._request(f"/admin/faq/{cid}")["title"]

            print("  1. the markers")
            open_record(a)
            s = shown()
            check("a clean record shows no unsaved marker", not (s["pill"] or s["row"] or s["tab"]), s)
            original_a = s["title"]
            type_at_end(" EDIT")
            s = shown()
            check("an edit shows the pill, marks the row, and puts a dot in the tab title",
                  s["pill"] and s["row"] and s["tab"], s)
            check("the pill is on screen at the top of the form",
                  page.locator("#unsaved-pill").is_visible()
                  and page.evaluate("document.getElementById('unsaved-pill').getBoundingClientRect().bottom < innerHeight"))

            print("  2. keep editing, Escape, a click outside")
            try_open(b)
            check("the page's own dialog asks, and confirm() is not used", shown()["dialog"] and not dialogs, dialogs)
            check("the dialog names the record", "EDIT" in page.inner_text("#leave-text"), page.inner_text("#leave-text"))
            check("Keep editing has the focus",
                  page.evaluate("document.activeElement && document.activeElement.id") == "leave-stay")
            page.click("#leave-stay")
            s = shown()
            check("Keep editing stays, with the edit in the form", s["id"] == a and s["title"].endswith(" EDIT")
                  and not s["dialog"] and s["pill"], s)
            try_open(b)
            page.keyboard.press("Escape")
            s = shown()
            check("Escape stays", s["id"] == a and s["title"].endswith(" EDIT") and not s["dialog"], s)
            try_open(b)
            page.mouse.click(10, 500)   # the backdrop, clear of the banner and the dialog
            s = shown()
            check("a click outside the dialog stays", s["id"] == a and s["title"].endswith(" EDIT")
                  and not s["dialog"], s)

            print("  3. discard")
            try_open(b)
            page.click("#leave-discard")
            page.wait_for_function(f"document.getElementById('edit-chunk-id')?.textContent === '{b}'", timeout=10000)
            s = shown()
            check("Discard opens the other record, with no marker", s["id"] == b and not (s["pill"] or s["row"]
                  or s["tab"]), s)
            check("the server never had the discarded edit", title_on_server(a) == original_a, title_on_server(a))

            print("  4. save, then continue")
            type_at_end(" SAVED")
            want = page.input_value("#edit-title")
            try_open(c)
            page.click("#leave-save")
            page.wait_for_function(f"document.getElementById('edit-chunk-id')?.textContent === '{c}'", timeout=15000)
            s = shown()
            check("Save, then continue opens the other record, with no marker",
                  s["id"] == c and not (s["pill"] or s["row"] or s["tab"]), s)
            check("the server has the saved edit", title_on_server(b) == want, title_on_server(b))

            print("  5. save, then continue, when the save cannot happen")
            page.fill("#edit-title", "")
            page.locator("#edit-title").dispatch_event("input")
            try_open(a)
            page.click("#leave-save")
            page.wait_for_timeout(800)
            s = shown()
            check("a save that cannot happen stays on the record, still marked", s["id"] == c and s["pill"], s)
            check("and says why", "Title is required" in page.inner_text("#action-status"),
                  page.inner_text("#action-status"))
            page.fill("#edit-title", "Kept")
            page.locator("#edit-title").dispatch_event("input")

            print("  6. New FAQ and the Trash ask the same way")
            page.click("#btn-new")
            page.wait_for_function("document.getElementById('leave-backdrop').classList.contains('open')", timeout=5000)
            page.click("#leave-stay")
            s = shown()
            check("New FAQ asks, and Keep editing stays", s["id"] == c and s["title"] == "Kept", s)
            page.click("#btn-new")
            page.wait_for_function("document.getElementById('leave-backdrop').classList.contains('open')", timeout=5000)
            page.click("#leave-discard")
            page.wait_for_function("document.getElementById('edit-chunk-id')?.textContent.startsWith('new')",
                                   timeout=5000)
            check("Discard opens a blank new FAQ", page.input_value("#edit-title") == "" and not shown()["pill"])
            type_at_end("A new question")
            check("a new FAQ with typing is marked", shown()["pill"] and shown()["tab"], shown())
            has_trash = page.evaluate("typeof showTrashed === 'function'")
            if has_trash:
                # Not awaited: showTrashed waits on the dialog this test answers next.
                page.evaluate("() => { showTrashed({chunk_id: 'faq_trash_probe', title: 't', text: '<p>t</p>'}); }")
                page.wait_for_function("document.getElementById('leave-backdrop').classList.contains('open')",
                                       timeout=5000)
                page.click("#leave-stay")
                check("a Trash item asks, and Keep editing stays",
                      page.input_value("#edit-title") == "A new question", shown())

            print("  7. a clean record moves without asking")
            page.click("#btn-discard")   # Discard edits asks with confirm(); dismissed means keep
            dialogs.clear()
            page.evaluate("setDirty(false)")
            open_record(a)
            open_record(b)
            check("no dialog of either kind between clean records", not shown()["dialog"] and not dialogs, dialogs)

            print("  8. closing the tab")
            # The closing page may be gone, and time.sleep would stop Playwright
            # delivering events, so the wait runs on a page that stays open.
            spare = ctx.new_page()
            type_at_end("!")
            dialogs.clear()
            page.close(run_before_unload=True)
            spare.wait_for_timeout(800)   # Playwright delivers the dialog event only during a call
            check("unsaved changes get the browser's leave warning", "beforeunload" in dialogs, dialogs)
            page = new_page()
            open_record(a)
            type_at_end("!")
            page.click("#btn-save")
            page.wait_for_function("document.getElementById('btn-save').textContent === 'Saved \u2713'", timeout=10000)
            check("a save clears the markers", not any(shown()[k] for k in ("pill", "row", "tab")), shown())
            dialogs.clear()
            page.close(run_before_unload=True)
            spare.wait_for_timeout(800)   # Playwright delivers the dialog event only during a call
            check("a saved record closes without a warning", not dialogs, dialogs)

            check("no script errors on the page", not errors, errors)
            browser.close()
    finally:
        h.stop()
        h.cleanup()
    print(f"\n{args.browser}: {h.checks} checks, {len(h.failures)} failed")
    sys.exit(1 if h.failures or not h.checks else 0)


if __name__ == "__main__":
    main()
