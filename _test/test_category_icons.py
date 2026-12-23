#!/usr/bin/env python3
"""Every FAQ category in the seed has its own icon on the FAQs page.

CAT_ICONS in web/faqs.html is matched by exact category title.  Until
1 December 2026 its keys said "US" where the titles say "U. S.", and four
categories had no entry, so nine of thirteen cards showed the generic 📄.

Titles edited later in the admin on production are not seen here; this
checks the seed, which `make refresh-seed` keeps in step with production.

    python3 _test/test_category_icons.py
"""
import json
import os
import re
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
failures = []


def check(label, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}{('  ' + str(detail)) if not ok else ''}")
    if not ok:
        failures.append(label)


def main():
    with open(os.path.join(REPO, "web", "faqs.html"), encoding="utf-8") as f:
        page = f.read()
    block = re.search(r"const CAT_ICONS = \{(.*?)\};", page, re.S)
    check("faqs.html has a CAT_ICONS map", block is not None)
    if not block:
        sys.exit(1)
    icons = dict(re.findall(r"'([^']+)':\s*'([^']+)'", block.group(1)))
    # Boat history categories share one icon, matched by pattern.
    boat_icon = re.search(r"const BOAT_HISTORY_ICON = '([^']+)';", page)
    boat_re = re.search(r"const BOAT_HISTORY_RE = /(.+)/;", page)
    check("faqs.html has the boat-history icon and pattern", boat_icon is not None and boat_re is not None)
    if not (boat_icon and boat_re):
        sys.exit(1)
    boat_icon, boat_re = boat_icon.group(1), re.compile(boat_re.group(1))
    check("the boat-history pattern takes 'USS Cod History'", bool(boat_re.match("USS Cod History")))
    check("and not a general category", not boat_re.match("U. S. WW2 Subs in General"))
    with open(os.path.join(REPO, "corpora", "dieselsubs_faq_categories.jsonl"), encoding="utf-8") as f:
        titles = [json.loads(line)["title"] for line in f if line.strip()]
    check("the seed has categories", len(titles) > 0)
    for t in titles:
        if t not in icons and boat_re.match(t):
            continue  # gets boat_icon
        check(f"category {t!r} has an icon", t in icons and icons[t] != "📄", icons.get(t))
    check("no listed category uses the boat-history icon", boat_icon not in icons.values(),
          [k for k, v in icons.items() if v == boat_icon])
    for k in icons:
        check(f"icon key {k!r} is a seed category", k in titles)
    used = [v for k, v in icons.items() if k in titles]
    check("no two categories share an icon", len(used) == len(set(used)), used)
    print(f"\n{'FAILED' if failures else 'ok'}: {len(failures)} failure(s)")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
