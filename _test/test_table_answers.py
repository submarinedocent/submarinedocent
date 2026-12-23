#!/usr/bin/env python3
"""A table in an answer reads as one line per row in Ask the Docent.

Until December 2026 every cell became its own paragraph (or, where a cell held
no paragraph, ran into the next one: "13/15/19445/8/1944").

    CONTENT_ROOT=corpora python3 _test/test_table_answers.py
"""
import html
import os
import re
import sys

from seed_guard import load_app

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main():
    m = load_app()
    failures = 0

    def check(label, ok, detail=""):
        nonlocal failures
        failures += not ok
        print(f"  {'PASS' if ok else 'FAIL'}  {label}{'' if ok else '  ' + str(detail)}")

    for name, cell in (("paragraph cells", "<td><p>{}</p></td>"), ("bare cells", "<td>{}</td>")):
        row = lambda *c: "<tr>" + "".join(cell.format(x) for x in c) + "</tr>"
        got = m.html_to_speakable("<p>Before.</p><table><tbody>" + row("Patrol", "From", "Sunk")
                                  + row("1", "3/15/1944", "0") + row("Totals", "&nbsp;", "<strong>6</strong>")
                                  + "</tbody></table><p>After.</p>")
        want = "Before.\n\nPatrol · From · Sunk\n\n1 · 3/15/1944 · 0\n\nTotals · 6\n\nAfter."
        check(name, got == want, repr(got))
    check("text without a table is unchanged",
          m.html_to_speakable("<p>One.</p><ul><li>Two</li></ul>") == "One.\n\n• Two")

    tables = [r for r in m.FAQ if "<table" in (r.get("text") or "")]
    for r in tables:
        lines = m.chunk_display_text(r).split("\n\n")
        for row in re.findall(r"(?is)<tr\b.*?</tr>", r["text"]):
            cells = [" ".join(html.unescape(re.sub(r"<[^>]+>", " ", c)).split())
                     for c in re.findall(r"(?is)<t[dh]\b[^>]*>(.*?)</t[dh]>", row)]
            want = " · ".join(c for c in cells if c)
            if want and want not in [" ".join(x.split()) for x in lines]:
                check(f"{r['chunk_id']} row", False, want)
    print(f"  {len(tables)} records with tables checked")
    print("FAILED" if failures else "ok")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
