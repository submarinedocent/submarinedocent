#!/usr/bin/env python3
"""The FAQ editor keeps what a visitor reads from a paste and drops how the
source looked.

    python _test/browser/faq_editor_paste.py --browser chromium|firefox|webkit

Starts the site on a temporary disk, never production.  Each case pastes
clipboard HTML of the kind Word, Google Docs and web pages put there, into
the answer editor of a real record, and reads back what Save would send.
The last case saves and reads the record from the server.

  1. Word: font size, font family, colour, mso- rules, classes, <o:p> and an
     empty spacing paragraph go; paragraphs, bold, italics and the link stay.
  2. Google Docs: the not-bold wrapper around the whole paste goes; bold and
     italics given by style become <b> and <i>.
  3. A javascript: link loses its link and keeps its words.
  4. A table keeps its rows, cells and column span, without styling.
  5. Plain text is left to the browser: the editor does not cancel it, and
     the browser inserts it.
  6. Saved: the server's record has the cleaned text and no style.
"""
import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from harness import PASSWORD, USER, Harness  # noqa: E402

WORD = """<html xmlns:o="urn:schemas-microsoft-com:office:office"><head><style>p.MsoNormal{font-size:11pt}</style></head>
<body><!--StartFragment--><p class=MsoNormal style='font-size:7.0pt;mso-bidi-font-family:Calibri;mso-bidi-theme-font:minor-latin'>
<span style='font-family:"Times New Roman";color:#8b949e'>First <b>bold</b> and <i>italic</i> words.<o:p></o:p></span></p>
<p class=MsoNormal><o:p>&nbsp;</o:p></p>
<p class=MsoNormal style='text-indent:.5in'>See <a href="https://example.org/x" style="color:red" target="_blank">a link</a>.</p>
<!--EndFragment--></body></html>"""

GDOCS = """<meta charset="utf-8"><b style="font-weight:normal;" id="docs-internal-guid-1a2b"><p dir="ltr" style="line-height:1.38;margin-top:0pt">
<span style="font-size:11pt;font-family:Arial,sans-serif;color:#000000;font-weight:700;">Bold run</span><span style="font-size:11pt;font-family:Arial,sans-serif;font-style:italic;"> italic run</span><span style="font-size:11pt;"> plain run</span></p></b>"""

UNSAFE = '<p>Do <a href="javascript:alert(1)">not follow</a> this.</p>'

TABLE = """<table style="border:1px solid" class="x"><tbody><tr><td colspan="2" style="font-size:7pt">Wide</td></tr>
<tr><td style="color:red">A</td><td><span style="font-family:Arial">B</span></td></tr></tbody></table>"""

BANNED = ("style=", "class=", "mso-", "<o:p", "<span", "<font", "font-size", "font-family", "color", "target=",
          "docs-internal", "dir=")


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
            page.goto(h.base + "/web/faq_editor.html")
            page.wait_for_selector(".entry-item", timeout=30000)
            cid = page.eval_on_selector(".entry-item", "e => e.dataset.id")
            page.locator(f'.entry-item[data-id="{cid}"]').click()
            page.wait_for_function(f"document.getElementById('edit-chunk-id') && "
                                   f"document.getElementById('edit-chunk-id').textContent === '{cid}'")

            # A real copy and paste, in every engine: a copy handler puts exactly
            # this clipboard on the system clipboard, and Ctrl/Cmd+V pastes it.
            # A synthetic paste event will not do: Firefox gives its handlers an
            # empty clipboard (seen 23 December 2026).
            page.evaluate("""() => {
              document.addEventListener('copy', ev => {
                const [html, plain] = window.__clip;
                if (html !== null) ev.clipboardData.setData('text/html', html);
                ev.clipboardData.setData('text/plain', plain);
                ev.preventDefault();
              }, true);
              window.addEventListener('paste', ev => { window.__cancelled = ev.defaultPrevented; });
            }""")

            def paste(html=None, plain="pasted"):
                """Replace the answer with a paste; return (cancelled, what Save sends)."""
                page.evaluate("""([html, plain]) => {
                  window.__clip = [html, plain]; window.__cancelled = null;
                  const e = document.getElementById('edit-html-editor');
                  e.focus();
                  const r = document.createRange(); r.selectNodeContents(e);
                  const s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
                }""", [html, plain])
                page.keyboard.press("ControlOrMeta+C")
                page.keyboard.press("ControlOrMeta+V")
                page.wait_for_timeout(200)
                return page.evaluate("[window.__cancelled, document.getElementById('edit-html-source').value]")

            def clean(text):
                return [b for b in BANNED if b in text]

            print("  1. a paste from Word")
            cancelled, out = paste(WORD)
            check("the editor takes the paste over", cancelled is True, cancelled)
            check("no styling, classes, mso- rules or <o:p> survive", not clean(out), (clean(out), out))
            check("bold, italics and the link stay",
                  "<b>bold</b>" in out and "<i>italic</i>" in out and '<a href="https://example.org/x">a link</a>' in out, out)
            check("two paragraphs: Word's empty spacing paragraph is gone", out.count("<p>") == 2, out)

            print("  2. a paste from Google Docs")
            cancelled, out = paste(GDOCS)
            check("no styling or Docs wrapper survives", not clean(out), (clean(out), out))
            check("bold and italics given by style become tags, and the not-bold wrapper is not bold",
                  "<b>Bold run</b>" in out and "<i> italic run</i>" in out and not out.startswith("<b>"), out)

            print("  2b. an empty italic holding a space, as Word leaves it")
            cancelled, out = paste('<p>these WW2 boats<i> </i>and boats<i>&nbsp;</i></span><span style="font-size:12pt">had a</span></p>')
            check("the space stays: no words run together", "boats and boats had a" in out and "<i>" not in out, out)

            print("  3. a javascript: link")
            cancelled, out = paste(UNSAFE)
            check("the link goes and its words stay", "<a" not in out and "not follow" in out, out)

            print("  4. a table")
            cancelled, out = paste(TABLE)
            check("rows, cells and the column span stay, without styling",
                  '<td colspan="2">Wide</td>' in out and "<td>A</td><td>B</td>" in out and not clean(out), out)

            print("  5. plain text")
            cancelled, out = paste(None, "just words")
            check("plain text is left to the browser, which inserts it", cancelled is False and "just words" in out,
                  (cancelled, out))

            print("  6. saved")
            cancelled, out = paste(WORD)
            page.click("#btn-save")
            page.wait_for_function("document.getElementById('btn-save').textContent === 'Saved ✓'", timeout=10000)
            text = h._request(f"/admin/faq/{cid}")["text"]
            check("the server's record has the cleaned text and no style",
                  "<b>bold</b>" in text and not clean(text), text)

            check("no script errors on the page", not errors, errors)
            browser.close()
    finally:
        h.stop()
        h.cleanup()
    print(f"\n{args.browser}: {h.checks} checks, {len(h.failures)} failed")
    sys.exit(1 if h.failures or not h.checks else 0)


if __name__ == "__main__":
    main()
