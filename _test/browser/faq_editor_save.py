#!/usr/bin/env python3
"""The FAQ editor's Save button confirms a save, and only a real one.

    python _test/browser/faq_editor_save.py --browser chromium|firefox|webkit

Starts the site on a temporary disk, never production.  Each save request is
held until the test lets it go, so "while the server has not replied" and
"typing during a save" are exact rather than a race.  The cases:

  1. A normal save: "Saving..." on the button and the line until the server
     replies, then a green "Saved (tick)" for about three seconds, green even
     with the pointer still on it, and "Saved at <time>" on the line.
  2. Two saves in a row: the second visibly goes through Saving... and Saved again.
  3. An edit after a save: the line says "Unsaved changes" at once.
  4. Typing during a save, both while the write is out and while the list
     reloads: everything typed stays in the form, the server has what was
     sent, and the line ends on "Unsaved changes", never "Saved".
  5. A forced failure (a 500, then a dropped connection): a red line that
     stays, an ordinary button, the form as typed, the server unchanged.
  6. A new record, with and without typing during its save.
"""
import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from harness import PASSWORD, USER, Harness  # noqa: E402

TICK = "Saved ✓"
GREEN = "rgb(35, 134, 54)"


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
            page = browser.new_page(http_credentials={"username": USER, "password": PASSWORD},
                                    viewport={"width": 1440, "height": 1000})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))

            # Save requests (PUT /admin/faq/<id>, POST /admin/faq) and list
            # reloads (GET /admin/faqs) wait here while hold[...] is set.
            hold = {"write": False, "list": False, "fail": None}
            held = []

            def on_write(route):
                if route.request.method not in ("PUT", "POST"):
                    return route.continue_()
                if hold["fail"] == "500":
                    return route.fulfill(status=500, content_type="application/json",
                                         body='{"detail": "forced failure"}')
                if hold["fail"] == "network":
                    return route.abort()
                if hold["write"]:
                    held.append(("write", route))
                else:
                    route.continue_()

            def on_list(route):
                if hold["list"]:
                    held.append(("list", route))
                else:
                    route.continue_()

            page.route("**/admin/faq/*", on_write)
            page.route("**/admin/faq", on_write)
            page.route("**/admin/faqs", on_list)

            def wait_held(kind):
                for _ in range(200):
                    if any(k == kind for k, _ in held):
                        return
                    page.wait_for_timeout(50)
                raise AssertionError(f"no {kind} request arrived")

            def release(kind):
                for item in [x for x in held if x[0] == kind]:
                    held.remove(item)
                    item[1].continue_()

            def line():
                return page.evaluate("""(() => { const l = document.getElementById('action-status');
                  return l.style.display === 'none' ? '' :
                    l.className.replace('status-msg status-', '') + ': ' + l.textContent; })()""")

            def button():
                return page.inner_text("#btn-save")

            def wait_saved():
                page.wait_for_function(f"document.getElementById('btn-save').textContent === '{TICK}'", timeout=10000)

            def wait_enabled():
                page.wait_for_function("!document.getElementById('btn-save').disabled", timeout=10000)

            def server_title(cid):
                return h._request(f"/admin/faq/{cid}")["title"]

            page.goto(h.base + "/web/faq_editor.html")
            page.wait_for_selector(".entry-item", timeout=30000)
            cid = page.eval_on_selector(".entry-item", "e => e.dataset.id")
            page.locator(f'.entry-item[data-id="{cid}"]').click()
            page.wait_for_function(f"document.getElementById('edit-chunk-id') && "
                                   f"document.getElementById('edit-chunk-id').textContent === '{cid}'")
            original = server_title(cid)

            print("  1. a normal save")
            page.fill("#edit-title", original + " A")
            hold["write"] = True
            page.click("#btn-save")
            wait_held("write")
            check("before the server replies: Saving… on the button and the line",
                  button() == "Saving…" and line() == "saving: Saving…", f"{button()} / {line()}")
            check("no Saved ✓ before the server replies", button() != TICK)
            hold["write"] = False
            release("write")
            wait_saved()
            bg = page.evaluate("getComputedStyle(document.getElementById('btn-save')).backgroundColor")
            check("Saved ✓ is green with the pointer still on the button", bg == GREEN, bg)
            check("line: Saved at <time>", line().startswith("ok: Saved at "), line())
            check("the server has the new title", server_title(cid) == original + " A")
            page.wait_for_function(f"document.getElementById('btn-save').textContent !== '{TICK}'", timeout=6000)
            check("the button turns ordinary again; the line stays",
                  button() == "Save changes" and line().startswith("ok: Saved at "), f"{button()} / {line()}")

            print("  2. two saves in a row")
            hold["write"] = True
            page.click("#btn-save")
            wait_held("write")
            check("the second save shows Saving… again", button() == "Saving…" and line() == "saving: Saving…")
            hold["write"] = False
            release("write")
            wait_saved()
            check("and then Saved ✓ again", line().startswith("ok: Saved at "))

            print("  3. an edit after a save")
            page.type("#edit-title", "B")
            check("line: Unsaved changes, button ordinary, at once",
                  line() == "unsaved: Unsaved changes" and button() == "Save changes", f"{button()} / {line()}")
            page.click("#btn-save")
            wait_saved()
            check("the next save: Saved at <time>",
                  line().startswith("ok: Saved at ") and server_title(cid) == original + " AB")

            print("  4. typing during a save")
            page.fill("#edit-title", original + " C")
            hold["write"] = hold["list"] = True
            page.click("#btn-save")
            wait_held("write")
            page.type("#edit-title", "D")                      # while the write is out
            page.click("#edit-html-editor")
            page.keyboard.press("End")
            page.keyboard.type(" typed-during-save")
            hold["write"] = False
            release("write")
            wait_held("list")
            page.type("#edit-title", "E")                      # while the list reloads
            hold["list"] = False
            release("list")
            wait_enabled()
            page.wait_for_timeout(300)
            check("everything typed is still in the title", page.input_value("#edit-title") == original + " CDE",
                  page.input_value("#edit-title"))
            check("and in the answer", "typed-during-save" in page.inner_text("#edit-html-editor"))
            check("the server has what was sent", server_title(cid) == original + " C", server_title(cid))
            check("the line ends on Unsaved changes; no Saved ✓",
                  line() == "unsaved: Unsaved changes" and button() == "Save changes", f"{button()} / {line()}")
            page.click("#btn-save")
            wait_saved()
            check("the next save sends the later typing", server_title(cid) == original + " CDE")

            print("  5. a forced failure")
            for kind in ("500", "network"):
                hold["fail"] = kind
                page.fill("#edit-title", original + " F" + kind)
                page.click("#btn-save")
                page.wait_for_function("document.getElementById('action-status').className.includes('status-err')",
                                       timeout=10000)
                page.wait_for_timeout(3500)
                want = "forced failure" if kind == "500" else "the site could not be reached"
                check(f"{kind}: a red Not saved line that stays, an ordinary button",
                      line() == f"err: Not saved: {want}. Your changes are still here." and button() == "Save changes",
                      f"{button()} / {line()}")
                check(f"{kind}: the form keeps the typing and the server is unchanged",
                      page.input_value("#edit-title") == original + " F" + kind and server_title(cid) == original + " CDE")
            hold["fail"] = None
            page.type("#edit-title", "G")
            check("an edit after the failure shows Unsaved changes", line() == "unsaved: Unsaved changes", line())
            page.click("#btn-save")
            wait_saved()
            check("Save then works", server_title(cid) == original + " FnetworkG")

            print("  6. a new record")
            page.click("#btn-new")
            page.fill("#edit-title", "Browser test question?")
            page.evaluate("""() => { const e = document.getElementById('edit-html-editor');
              e.innerHTML = '<p>Browser test answer.</p>'; e.dispatchEvent(new Event('input')); }""")
            hold["write"] = True
            page.click("#btn-save")
            wait_held("write")
            page.type("#edit-title", " more")
            hold["write"] = False
            release("write")
            wait_enabled()
            page.wait_for_timeout(300)
            new_id = page.inner_text("#edit-chunk-id")
            check("typing during a create: the new ID shows, the typing stays, Unsaved changes",
                  new_id.startswith("faq_") and page.input_value("#edit-title") == "Browser test question? more"
                  and line() == "unsaved: Unsaved changes", f"{new_id} / {page.input_value('#edit-title')} / {line()}")
            page.click("#btn-save")
            wait_saved()
            check("the next save updates that record rather than making another",
                  server_title(new_id) == "Browser test question? more")
            page.click("#btn-new")
            page.fill("#edit-title", "Second browser test question?")
            page.evaluate("""() => { const e = document.getElementById('edit-html-editor');
              e.innerHTML = '<p>Second answer.</p>'; e.dispatchEvent(new Event('input')); }""")
            page.click("#btn-save")
            wait_saved()
            check("a plain create: Created <id> at <time>", line().startswith("ok: Created faq_"), line())

            check("no script errors on the page", not errors, errors)
            browser.close()
    finally:
        h.stop()
        h.cleanup()
    print(f"\n{args.browser}: {h.checks} checks, {len(h.failures)} failed")
    sys.exit(1 if h.failures or not h.checks else 0)


if __name__ == "__main__":
    main()
